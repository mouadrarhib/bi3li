"""Run one controlled DeepSeek mode or replay its saved completions without network access."""

import argparse
import json
import os
import shutil
from pathlib import Path
from time import perf_counter
from uuid import UUID

import httpx
from sqlalchemy.orm import sessionmaker

from app.core.config import DeepSeekSettings
from app.customer_intelligence.pipeline import analyze_message
from app.customer_intelligence.provider import DeepSeekExtractor, ExtractionError
from app.customer_intelligence.schemas import Message
from app.customer_intelligence.views import persisted_state
from evaluation.transport import EvaluationTransport
from tests.integration.conftest import isolated_postgres
from tests.integration.customer_intelligence.conftest import inbox_factory

TURNS = Path(__file__).with_name("five_turns.json")


def configure_postgres() -> None:
    """Prefer installed tools, falling back to the documented user-local distribution."""
    tools = ("initdb", "pg_ctl")
    if all(shutil.which(tool) for tool in tools):
        return
    data = Path(os.getenv("XDG_DATA_HOME") or Path.home() / ".local/share")
    root = data / "bi3li/postgresql/usr"
    if not all(shutil.which(str(root / "bin" / tool)) for tool in tools):
        raise FileNotFoundError(f"Install initdb and pg_ctl on PATH or in {root / 'bin'}")
    for name, directory in (("PATH", "bin"), ("LD_LIBRARY_PATH", "lib64")):
        os.environ[name] = os.pathsep.join(filter(None, (str(root / directory), os.getenv(name))))


def replay_response(row: dict) -> httpx.Response:
    if row.get("http_status") != 200:
        return httpx.Response(row.get("http_status", 503))
    return httpx.Response(
        200,
        json={
            "choices": [
                {"finish_reason": row["finish_reason"], "message": {"content": row["raw_json"]}}
            ],
            "usage": row["usage"],
        },
    )


def run(args: argparse.Namespace) -> None:
    configure_postgres()
    turns = json.loads(TURNS.read_text())
    rows = []
    headers = {}
    transport = None
    if not args.live:
        rows = [json.loads(line) for line in args.replay.read_text().splitlines()]
        if [r["customer"] for r in rows] != [m for m, _ in turns] or any(
            r["thinking"] != args.thinking for r in rows
        ):
            raise ValueError("Recording does not match this conversation and thinking mode.")
        transport = httpx.MockTransport(lambda _: replay_response(rows[index]))
    else:
        settings = DeepSeekSettings()
        if settings.model != "deepseek-flash":
            raise ValueError("The evaluation budget is for deepseek-flash only.")
        headers["Authorization"] = "Bearer " + settings.api_key.get_secret_value()
        transport = EvaluationTransport()

    # Flash peak rates, in nanodollars. Reserve all misses and maximum output before sending.
    spent = 0
    reserved = 0

    def before(request: httpx.Request) -> None:
        nonlocal started, reserved, spent
        payload = json.loads(request.content)
        reserve = (len(request.content) + 2048) * 300 + payload["max_tokens"] * 1200
        if not rows and spent + reserve > 100_000_000:
            raise RuntimeError("Stopping before exceeding the $0.10 run budget.")
        reserved = reserve if not rows else 0
        spent += reserved
        record["ai_input"] = payload
        started = perf_counter()

    def after(response: httpx.Response) -> None:
        nonlocal spent
        response.read()
        record["http_status"] = response.status_code
        if not rows:
            record["api_seconds"] = round(perf_counter() - started, 4)
        if not response.is_success:
            return
        body = response.json()
        choice, usage = body["choices"][0], body["usage"]
        cost = (
            usage["prompt_cache_hit_tokens"] * 6
            + usage["prompt_cache_miss_tokens"] * 300
            + usage["completion_tokens"] * 1200
        )
        spent += cost - reserved
        record.update(
            raw_json=choice["message"]["content"],
            finish_reason=choice["finish_reason"],
            usage=usage,
            peak_price_usd=cost / 1e9,
        )

    started = 0.0
    with (
        args.output.open("x", encoding="utf-8") as output,
        isolated_postgres() as (engine, _),
        httpx.Client(
            headers=headers,
            transport=transport,
            trust_env=False,
            event_hooks={"request": [before], "response": [after]},
        ) as client,
    ):
        # A stable namespace gives identical source IDs and operation keys across fresh clusters.
        box = inbox_factory(sessionmaker(bind=engine))(conversation_id=UUID(int=1))
        version = rows[0].get("extraction_version", 2) if rows else settings.extraction_version
        provider = DeepSeekExtractor(
            client, model="deepseek-flash", thinking=args.thinking, extraction_version=version
        )
        for index, (message, expected) in enumerate(turns):
            record = {
                "turn": index + 1,
                "customer": message,
                "expected": expected,
                "thinking": args.thinking,
                "extraction_version": version,
                "replay": bool(rows),
            }
            mid = box.stage(
                Message(
                    source_message_id=str(index + 1),
                    source_part="text",
                    speaker="customer",
                    revision=1,
                    text=message,
                )
            )
            try:
                result = analyze_message(box.reopen(), mid, provider, evaluate=True)
                record.update(
                    validation=result.validation.model_dump(mode="json"),
                    persisted_state=result.persisted_state,
                )
                if result.persisted_state != persisted_state(box.reopen().state):
                    raise RuntimeError("Reloaded projection mismatch.")
            except ExtractionError:
                record.update(
                    error="incomplete_or_unavailable",
                    persisted_state=persisted_state(box.reopen().state),
                )
                if "usage" not in record:
                    raise
            finally:
                output.write(json.dumps(record, ensure_ascii=False) + "\n")
                output.flush()
            print(
                index + 1,
                record["finish_reason"],
                record["usage"]["total_tokens"],
                "tokens; accepted:",
                len(record.get("validation", {}).get("accepted", {})),
            )
    print(f"Peak-rate estimate for recorded usage: ${spent / 1e9:.6f}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--replay", type=Path)
    mode.add_argument("--live", action="store_true")
    parser.add_argument("--thinking", choices=("enabled", "disabled"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    run(parser.parse_args())


if __name__ == "__main__":
    main()
