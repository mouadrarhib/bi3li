import asyncio
import json
from base64 import b64encode
from unittest.mock import patch

import httpx
import pytest

from app.core.config import ASRSettings
from app.transcription.errors import TranscriptionError
from app.transcription.provider import MAX_RESPONSE_BYTES, FihriaProvider, Transcript


@pytest.fixture
def call_provider():
    def transcribe(handler, *, read_timeout=45):
        settings = ASRSettings(
            _env_file=None,
            base_url="http://127.0.0.1:8090",
            connect_timeout_seconds=2,
            read_timeout_seconds=read_timeout,
        )
        transport = httpx.MockTransport(handler)
        real_client = httpx.AsyncClient
        with patch(
            "app.transcription.provider.httpx.AsyncClient",
            side_effect=lambda **options: real_client(transport=transport, **options),
        ) as client:
            try:
                return FihriaProvider(settings).transcribe(b"local WAV")
            finally:
                assert client.call_args.kwargs["trust_env"] is False
                assert client.call_args.kwargs["follow_redirects"] is False

    return transcribe


@pytest.mark.parametrize(
    ("raw", "language", "text"),
    [
        (" language Darija<asr_text>التلفون ديالي  ", "Darija", "التلفون ديالي"),
        ("language Darijaالتلفون ديالي", "Darija", "التلفون ديالي"),
        ("language DarijaBonjour", "Darija", "Bonjour"),
        ("language FrenchBonjour à tous", "French", "Bonjour à tous"),
        ("language ArabicBonjour يا ناس", "Arabic", "Bonjour يا ناس"),
        (
            "language French<asr_text> Bonjour \n tout le monde ",
            "French",
            "Bonjour \n tout le monde",
        ),
        (" Bonjour ", None, "Bonjour"),
        ("language Darija<asr_text>", "Darija", ""),
    ],
)
def test_fihria_audio_request_and_response(call_provider, raw, language, text):
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url == "http://127.0.0.1:8090/v1/chat/completions"
        assert request.extensions["timeout"]["connect"] == 2
        assert request.extensions["timeout"]["read"] == 45
        assert json.loads(request.content) == {
            "messages": [
                {"role": "system", "content": ""},
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "input_audio",
                            "input_audio": {
                                "data": b64encode(b"local WAV").decode("ascii"),
                                "format": "wav",
                            },
                        }
                    ],
                },
            ],
            "temperature": 0,
            "max_tokens": 512,
        }
        return httpx.Response(200, json={"choices": [{"message": {"content": raw}}]})

    result = call_provider(respond)

    assert result == Transcript(text, language)


@pytest.mark.parametrize(
    ("response", "kind"),
    [
        (httpx.ConnectTimeout("private diagnostic"), "timeout"),
        (httpx.ReadTimeout("private diagnostic"), "timeout"),
        (httpx.ConnectError("private diagnostic"), "unavailable"),
        (httpx.Response(503, text="private diagnostic"), "unavailable"),
        (httpx.Response(504), "timeout"),
        (httpx.Response(400, text="private diagnostic"), "bad_response"),
        (httpx.Response(307, headers={"Location": "http://other.test"}), "bad_response"),
        (httpx.Response(200, text="private diagnostic"), "bad_response"),
        (httpx.Response(200, content=b"x" * (MAX_RESPONSE_BYTES + 1)), "bad_response"),
        (httpx.Response(200, headers={"Content-Encoding": "gzip"}), "bad_response"),
        (httpx.Response(200, json={"choices": []}), "bad_response"),
        (httpx.Response(200, json={"choices": [{"message": {"content": None}}]}), "bad_response"),
        (
            httpx.Response(200, json={"choices": [{"message": {"content": "a\x00b"}}]}),
            "bad_response",
        ),
    ],
)
def test_fihria_maps_errors_without_exposing_upstream_data(call_provider, response, kind):
    def respond(request):
        assert request.url.host == "127.0.0.1"
        if isinstance(response, Exception):
            raise response
        return response

    with pytest.raises(TranscriptionError) as error:
        call_provider(respond)

    assert error.value.kind == kind
    assert "private diagnostic" not in str(error.value)


def test_asr_settings_load_environment_overrides(monkeypatch):
    monkeypatch.setenv("ASR_BASE_URL", "http://localhost:8091")
    monkeypatch.setenv("ASR_CONNECT_TIMEOUT_SECONDS", "1.5")
    monkeypatch.setenv("ASR_READ_TIMEOUT_SECONDS", "45")
    monkeypatch.setenv("ASR_CONVERSION_TIMEOUT_SECONDS", "12")

    settings = ASRSettings(_env_file=None)

    assert str(settings.base_url) == "http://localhost:8091/"
    assert settings.connect_timeout_seconds == 1.5
    assert settings.read_timeout_seconds == 45
    assert settings.conversion_timeout_seconds == 12
    assert settings.request_timeout_seconds == 91.5


def test_fihria_total_timeout_closes_a_stalled_response(call_provider):
    class StalledResponse(httpx.AsyncByteStream):
        closed = False

        async def __aiter__(self):
            yield b"{"
            await asyncio.Event().wait()

        async def aclose(self):
            self.closed = True

    stream = StalledResponse()
    with (
        patch.object(ASRSettings, "request_timeout_seconds", 0.05),
        pytest.raises(TranscriptionError) as error,
    ):
        call_provider(lambda _request: httpx.Response(200, stream=stream))

    assert error.value.kind == "timeout"
    assert stream.closed
