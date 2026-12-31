"""Prepare one approved GoWA API send at a time; preview makes no send request."""

import argparse
import os
import time
from contextlib import ExitStack
from fcntl import LOCK_EX, LOCK_NB, flock

import httpx
from live_capture import (
    API,
    CONTACTS,
    LOCAL,
    PERSON,
    SLOT,
    api,
    authorization,
    clock,
    record,
    trace_rows,
)

CASES = {
    "text": ("message", None, None),
    "vehicle-01": ("image", "vehicle-01.jpg", "image/jpeg"),
    "vehicle-02": ("image", "vehicle-02.jpg", "image/jpeg"),
    "vehicle-03": ("image", "vehicle-03.jpg", "image/jpeg"),
    "voice": ("audio", "test-voice.ogg", "audio/ogg"),
    "pdf": ("file", "test-document.pdf", "application/pdf"),
}


def recipient():
    contacts = set(CONTACTS.read_text().splitlines()) if CONTACTS.is_file() else set()
    if len(contacts) != 1:
        raise SystemExit("The live probe requires exactly one authorized contact in the existing allowlist.")
    phone = contacts.pop()
    if not PERSON.fullmatch(phone) or not phone.endswith("@s.whatsapp.net"):
        raise SystemExit("The existing allowlist must contain one international phone JID.")
    return phone


def prepare(case):
    phone = recipient()
    endpoint, filename, mime = CASES[case]
    label = f"m1262-api-{case}"
    headers = {
        "Authorization": authorization(), "X-Device-Id": SLOT, "Idempotency-Key": label,
    }
    fields = {"phone": phone}
    if endpoint == "message":
        fields["message"] = f"{label} — Bi3Li lab test"
        return label, endpoint, headers, {"json": fields}
    path = LOCAL / "fixtures" / filename
    if not 0 < path.stat().st_size <= 2_000_000:
        raise SystemExit("The synthetic fixture is outside the lab limit.")
    if endpoint == "audio":
        fields["ptt"] = "true"
    else:
        fields["caption"] = label
    return label, endpoint, headers, {"data": fields, "files": {endpoint: (filename, path.read_bytes(), mime)}}


def probe(case, execute):
    label, endpoint, headers, options = prepare(case)
    print(f"{label}: POST /send/{endpoint}, eval-a, sole authorized recipient, one request.")
    if not execute:
        return
    if input(f"Type SEND {case} only after explicit approval: ").strip() != f"SEND {case}":
        raise SystemExit("No send attempted.")
    with ExitStack() as stack:
        lock = stack.enter_context((LOCAL / "outbound.lock").open("a"))
        flock(lock, LOCK_EX | LOCK_NB)
        if any(row["kind"] == "api_begin" and row["label"] == label for row in trace_rows()):
            raise SystemExit("An attempt is already recorded. Reconcile before considering any resend.")
        status = api(f"/devices/{SLOT}/status")
        if not (status["is_connected"] and status["is_logged_in"]):
            raise SystemExit("The test account is disconnected.")
        client = stack.enter_context(httpx.Client(base_url=API, timeout=55, trust_env=False))
        start = clock()
        record("api_begin", at=start, durable=True, label=label)
        try:
            response = client.post(f"/send/{endpoint}", headers=headers, **options)
        except httpx.HTTPError as error:
            record("api_result", label=label, outcome="unknown", error=type(error).__name__)
            raise SystemExit("Transport failed; outcome unknown. Do not retry automatically.") from None
        elapsed_ms = (time.monotonic_ns() - start["monotonic_ns"]) / 1e6
        try:
            payload = response.json()
            message_id = (payload.get("results") or {}).get("message_id")
        except (ValueError, AttributeError):
            message_id = None
        accepted = response.is_success and bool(message_id)
        outcome = (
            "accepted" if accepted else "rejected" if 400 <= response.status_code < 500 else "unknown"
        )
        record("api_result", label=label, status=response.status_code, message_id=message_id,
               acceptance_ms=round(elapsed_ms, 3), outcome=outcome)
        print(f"HTTP {response.status_code}, {elapsed_ms:.2f} ms, {outcome}, message ID: {message_id}")


def report():
    rows = trace_rows()
    starts = {row["label"]: row["monotonic_ns"] for row in rows if row["kind"] == "api_begin"}
    for row in rows:
        if row["kind"] != "api_result":
            continue
        print(row["label"], row["outcome"], row.get("acceptance_ms"), "ms", row.get("message_id"))
        if not row.get("message_id"):
            continue
        for receipt in ("delivered", "read"):
            for channel in ("webhook", "websocket"):
                matches = [event["monotonic_ns"] for event in rows
                           if event["kind"] == channel and event.get("message_id") == row["message_id"]
                           and event.get("receipt") == receipt]
                if matches:
                    duration = (min(matches) - starts[row["label"]]) / 1e6
                    print(f"  {channel} {receipt}: {duration:.2f} ms from request start ({len(matches)} observations)")
                else:
                    print(f"  {channel} {receipt}: not observed")


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=(*CASES, "report"))
    parser.add_argument("--send", action="store_true", help="Request one interactive confirmation.")
    args = parser.parse_args()
    if args.case == "report":
        report()
    else:
        probe(args.case, args.send)


if __name__ == "__main__":
    main()
