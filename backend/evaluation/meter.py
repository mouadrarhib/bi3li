"""One pre-flight ledger per run, including worker retries and failed requests."""

import json
from collections.abc import Callable
from dataclasses import dataclass
from time import perf_counter

import httpx

from app.ai_admin.service import AIBlocked
from evaluation.compare import replay_response
from evaluation.grouped_samples import grouped_sample
from evaluation.scenarios import Case, reconstructed


class BudgetStop(RuntimeError):
    pass


@dataclass
class Budget:
    limit: int
    spent: int = 0

    def reserve(self, request_bytes: int, maximum: int) -> int:
        # Flash peak prices in nanodollars, as in evaluation.compare.
        amount = (request_bytes + 2048) * 300 + maximum * 1200
        if self.spent + amount > self.limit:
            raise BudgetStop
        self.spent += amount
        return amount


def usage_cost(usage: dict) -> int | None:
    prompt, output = usage.get("prompt_tokens"), usage.get("completion_tokens")
    if not all(type(n) is int and n >= 0 for n in (prompt, output)):
        return None
    hit = usage.get("prompt_cache_hit_tokens", 0)
    if type(hit) is not int or not 0 <= hit <= prompt:
        return None
    # DeepSeek includes reasoning tokens in completion_tokens.
    return hit * 6 + (prompt - hit) * 300 + output * 1200


class Exchange:
    def __init__(
        self,
        case: Case,
        budget: Budget,
        live: httpx.HTTPTransport | None,
        tape: list[dict] | None,
        calls: list[dict],
        *,
        extraction_fixture: Callable[[dict], str] | None = None,
        extraction_only: bool = False,
    ):
        self.case, self.budget, self.live = case, budget, live
        self.tape, self.calls = tape, calls
        self.attempt = 1
        self.truncated = False
        self.grouped = False
        self.on_reply = lambda: None
        self.extraction_fixture = extraction_fixture
        self.extraction_only = extraction_only

    def __call__(self, request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        if (
            request.url != "https://api.deepseek.com/chat/completions"
            or request.method != "POST"
            or payload["model"] != "deepseek-flash"
        ):
            raise RuntimeError("Unexpected provider request")
        context = json.loads(payload["messages"][1]["content"])
        phase = (
            "extraction"
            if "new_evidence" in context
            else "automatic"
            if "automatic_items" in context
            else "reply"
        )
        if self.extraction_only and phase != "extraction":
            raise RuntimeError("Unexpected non-extraction request")
        index = len(self.calls)
        if self.truncated and self.tape is not None and index == len(self.tape):
            raise BudgetStop
        row = {
            "phase": phase,
            "model": payload["model"],
            "max_tokens": payload["max_tokens"],
            "thinking": payload.get("thinking"),
            "attempt": self.attempt,
            "context": context,
            "usage": {},
            "http_status": 503,
            "raw_json": None,
            "finish_reason": None,
            "request_bytes": len(request.content),
        }
        started = perf_counter()
        if self.live is not None:
            reserved = self.budget.reserve(len(request.content), payload["max_tokens"])
            row["reserved_usd"] = reserved / 1e9
        self.calls.append(row)
        try:
            if self.live is not None:
                try:
                    response = self.live.handle_request(request)
                    try:
                        response.read()
                    finally:
                        response.close()
                except AIBlocked:
                    raise BudgetStop from None
                except httpx.HTTPError:
                    row["transport_error"] = True
                    return httpx.Response(503)
                row["http_status"] = response.status_code
                if response.status_code == 200:
                    try:
                        body = response.json()
                        (choice,) = body["choices"]
                        usage = body.get("usage") or {}
                        row["usage"] = {
                            k: usage[k]
                            for k in (
                                "prompt_tokens",
                                "completion_tokens",
                                "total_tokens",
                                "prompt_cache_hit_tokens",
                                "prompt_cache_miss_tokens",
                            )
                            if type(usage.get(k)) is int
                        }
                        reasoning = (usage.get("completion_tokens_details") or {}).get(
                            "reasoning_tokens"
                        )
                        if type(reasoning) is int:
                            row["usage"]["reasoning_tokens"] = reasoning
                        row.update(
                            raw_json=choice["message"].get("content"),
                            finish_reason=choice["finish_reason"],
                        )
                    except (ValueError, KeyError, TypeError, AttributeError):
                        row["invalid_response"] = True
                    cost = usage_cost(row["usage"])
                    if cost is not None:
                        self.budget.spent += cost - reserved
                result = response
            elif self.tape is not None:
                saved = self.tape[index]
                if saved["phase"] != phase or saved.get("attempt", self.attempt) != self.attempt:
                    raise ValueError("Recording stage mismatch")
                if self.extraction_only and any(
                    saved[key] != row[key] for key in ("context", "model", "thinking", "max_tokens")
                ):
                    raise ValueError("Recorded extraction context or settings mismatch")
                for key in ("raw_json", "finish_reason", "usage", "http_status"):
                    row[key] = saved[key]
                result = replay_response(row)
            else:
                if not (self.case.fault == "retry" and index == 0):
                    row.update(
                        http_status=200,
                        finish_reason="stop",
                        raw_json=self.extraction_fixture(context)
                        if self.extraction_fixture
                        else reconstructed(self.case, context, phase),
                    )
                    if self.grouped and phase == "extraction":
                        row["raw_json"] = grouped_sample(row["raw_json"])
                result = replay_response(row)
            if phase != "extraction":
                self.on_reply()
            return result
        finally:
            cost = usage_cost(row["usage"])
            row["estimated_usd"] = cost / 1e9 if cost is not None else row.get("reserved_usd", 0)
            row["seconds"] = perf_counter() - started
            try:
                row["decision"] = json.loads(row["raw_json"])
            except (TypeError, ValueError):
                row["decision"] = None
