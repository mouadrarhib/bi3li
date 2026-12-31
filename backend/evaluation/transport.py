"""Enforce platform accounting even when a paid evaluator uses an isolated replay database."""

import json
from time import perf_counter

import httpx

from app.ai_admin.service import Accounting, ai_scope
from app.core.config import DeepSeekSettings
from app.customer_intelligence.provider import ExtractionError, completion_content, reported_usage
from app.db.session import get_session_factory


class EvaluationTransport(httpx.HTTPTransport):
    def __init__(self) -> None:
        settings = DeepSeekSettings()
        if not settings.enabled or settings.evaluation_owner_id is None:
            raise ValueError("Paid evaluation requires enabled AI and a platform administrator billing account.")
        super().__init__(trust_env=False, retries=0)
        self.owner = settings.evaluation_owner_id
        self.accounting = Accounting(get_session_factory(), evaluation_owner=self.owner)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if request.method != "POST" or request.url != "https://api.deepseek.com/chat/completions":
            raise ValueError("Unexpected evaluation transport destination.")
        payload = json.loads(request.content)
        context = json.loads(payload["messages"][1]["content"])
        feature = ("extraction" if "new_evidence" in context else
                   "automatic_reply" if "automatic_items" in context else "reply")
        with ai_scope(self.owner, feature):
            reservation = self.accounting.reserve(payload["model"], len(request.content), payload["max_tokens"])
        started = perf_counter()
        status = None
        outcome = "transport_error"
        body = b""
        try:
            response = super().handle_request(request)
            try:
                status = response.status_code
                body = response.read()
            finally:
                response.close()
            outcome = "http_error"
            if response.is_success:
                try:
                    completion_content(body)
                except ExtractionError:
                    outcome = "invalid_completion"
                else:
                    outcome = "completed"
            return response
        finally:
            self.accounting.settle(reservation, outcome=outcome, status=status, usage=reported_usage(body),
                                   elapsed_ms=round((perf_counter() - started) * 1000))
