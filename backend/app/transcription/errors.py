from typing import Literal

ErrorKind = Literal[
    "not_found",
    "pending",
    "busy",
    "unsupported_audio",
    "invalid_audio",
    "timeout",
    "unavailable",
    "storage_unavailable",
    "bad_response",
]


class TranscriptionError(Exception):
    def __init__(self, kind: ErrorKind, detail: str) -> None:
        super().__init__(detail)
        self.kind = kind
