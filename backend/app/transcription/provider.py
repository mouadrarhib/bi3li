import asyncio
import re
from base64 import b64encode
from typing import NamedTuple, Protocol

import httpx
from pydantic import BaseModel, Field, ValidationError

from app.core.config import ASRSettings
from app.transcription.errors import TranscriptionError

MAX_RESPONSE_BYTES = 1024 * 1024
# Prefer the explicit marker. Without it, known languages may run into a Latin word.
MARKED_LANGUAGE = re.compile(r"^language\s+([A-Za-z]+)\s*<asr_text>")
UNMARKED_LANGUAGE = re.compile(r"^language\s+(Darija|Arabic|French|English|[A-Za-z]+)\s*")


class Transcript(NamedTuple):
    text: str
    language: str | None


class TranscriptionProvider(Protocol):
    def transcribe(self, wav: bytes) -> Transcript: ...


class _Message(BaseModel):
    content: str = Field(pattern=r"^[^\x00]*$")


class _Choice(BaseModel):
    message: _Message


class _Completion(BaseModel):
    choices: list[_Choice] = Field(min_length=1)


class FihriaProvider:
    def __init__(self, settings: ASRSettings) -> None:
        self.settings = settings

    def transcribe(self, wav: bytes) -> Transcript:
        try:
            completion = _Completion.model_validate_json(asyncio.run(self._complete(wav)))
        except (TimeoutError, httpx.TimeoutException):
            raise TranscriptionError("timeout", "Transcription server timed out.") from None
        except httpx.RequestError:
            raise TranscriptionError("unavailable", "Transcription server unavailable.") from None
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status == 504:
                raise TranscriptionError("timeout", "Transcription server timed out.") from None
            if status >= 500 or status == 429:
                raise TranscriptionError(
                    "unavailable", "Transcription server unavailable."
                ) from None
            raise TranscriptionError(
                "bad_response", "Transcription server rejected the request."
            ) from None
        except ValidationError:
            raise TranscriptionError(
                "bad_response", "Invalid transcription server response."
            ) from None

        raw = completion.choices[0].message.content.strip()
        prefix = MARKED_LANGUAGE.match(raw) or UNMARKED_LANGUAGE.match(raw)
        text = raw[prefix.end() :] if prefix else raw.removeprefix("<asr_text>")
        return Transcript(text.strip(), prefix[1] if prefix else None)

    async def _complete(self, wav: bytes) -> bytearray:
        payload = {
            "messages": [
                {"role": "system", "content": ""},
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "input_audio",
                            "input_audio": {
                                "data": b64encode(wav).decode("ascii"),
                                "format": "wav",
                            },
                        }
                    ],
                },
            ],
            "temperature": 0,
            "max_tokens": 512,
        }
        body = bytearray()
        async with (
            asyncio.timeout(self.settings.request_timeout_seconds),
            httpx.AsyncClient(
                base_url=str(self.settings.base_url),
                timeout=httpx.Timeout(
                    self.settings.read_timeout_seconds,
                    connect=self.settings.connect_timeout_seconds,
                ),
                trust_env=False,
                follow_redirects=False,
                headers={"Accept-Encoding": "identity"},
            ) as client,
            client.stream("POST", "v1/chat/completions", json=payload) as response,
        ):
            response.raise_for_status()
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                raise TranscriptionError("bad_response", "Invalid transcription server response.")
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                    raise TranscriptionError("bad_response", "Transcription response too large.")
                body.extend(chunk)
        return body
