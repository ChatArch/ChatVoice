import base64
import http.client
import json
from contextlib import nullcontext

import pytest
from click.testing import CliRunner

from chatvoice.cli import main

TOKEN = "cv_example_fake_token"


@pytest.fixture
def service(monkeypatch):
    class Response:
        status = 200
        headers = {"Content-Type": "audio/wav", "X-TTS-Model": "example-model", "X-Audio-Id": "clip1"}
        body = b"RIFF\x08\x00\x00\x00WAVEdata"
        calls = []

        def read(self, limit):
            return self.body[:limit]

        def getheader(self, key, default=None):
            return self.headers.get(key, default)

    reply = Response()

    class Fake:
        def __init__(self, host, port, timeout):
            assert (host, port) == ("voice.example.org", None)

        def request(self, method, path, body=None, headers=None):
            assert headers["Authorization"] == "Bearer " + TOKEN
            reply.calls.append((method, path, json.loads(body) if body else None))

        def getresponse(self):
            return nullcontext(reply)

        def close(self):
            pass

    monkeypatch.setenv("VOICE_BASE_URL", "https://voice.example.org/")
    monkeypatch.setenv("CUSTOM_TOKEN", TOKEN)
    monkeypatch.setattr(http.client, "HTTPSConnection", Fake)
    return reply


def run(*args):
    result = CliRunner().invoke(main, ["speech", *args, "--token-env", "CUSTOM_TOKEN", "--json"])
    assert TOKEN not in result.output
    return result


def test_voice_list(service):
    service.headers = {"Content-Type": "application/json; charset=utf-8"}
    service.body = b'{"object":"list","data":[{"id":"example","models":["qwen3-tts"]}]}'
    result = run("voices")
    assert result.exit_code == 0
    assert service.calls == [("GET", "/v1/voices", None)]
    assert json.loads(result.output)["data"][0]["id"] == "example"


def test_register_and_delete_require_explicit_submission_and_consent(tmp_path, service):
    from test_speech_service import wav

    path = tmp_path / "private.wav"
    path.write_bytes(wav())
    args = ["register", "--name", "private", "--reference", str(path), "--prompt-text", "transcript"]
    assert run(*args, "--submit").exit_code != 0
    assert run(*args, "--consent").exit_code == 0
    assert not service.calls
    key = "usr-" + "b" * 32
    service.status = 201
    service.headers = {"Content-Type": "application/json"}
    service.body = json.dumps({"id": key, "name": "private", "kind": "custom"}).encode()
    result = run(*args, "--submit", "--consent")
    assert result.exit_code == 0 and json.loads(result.output)["id"] == key
    assert "private" not in result.output and "transcript" not in result.output
    assert service.calls == [("POST", "/v1/voices", {"name": "private", "prompt_text": "transcript",
                             "reference_audio_base64": base64.b64encode(wav()).decode(), "consent": True})]
    assert run("delete", key).exit_code == 0 and len(service.calls) == 1
    service.status = 200
    service.body = json.dumps({"id": key, "deleted": True}).encode()
    assert run("delete", key, "--submit").exit_code == 0
    assert service.calls[-1] == ("DELETE", "/v1/voices/" + key, None)


def test_speech_language_flag_is_validated_and_forwarded(tmp_path, service):
    args = ["gen", "こんにちは", "--voice", "demo", "--out", str(tmp_path / "ja.wav"), "--submit", "--language"]
    assert run(*args, "invalid").exit_code != 0 and not service.calls
    result = run(*args, "ja")
    assert result.exit_code == 0 and json.loads(result.output)["language"] == "ja"
    assert service.calls[0][2]["language"] == "ja"


@pytest.mark.parametrize("fmt", ["wav", "mp3"])
def test_submit_speech_once(tmp_path, service, fmt):
    if fmt == "mp3":
        service.body = b"ID3audio"
        service.headers["Content-Type"] = "audio/mpeg"
    path = tmp_path / ("test." + fmt)
    args = ["gen", "你好", "--voice", "demo", "--model", "qwen3-tts", "--out", str(path), "--save", "--submit"]
    result = run(*args)
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["audio_id"] == "clip1"
    assert path.read_bytes() == service.body
    assert run(*args).exit_code != 0 and path.read_bytes() == service.body
    assert service.calls == [("POST", "/v1/audio/speech", {
        "input": "你好", "voice": "demo", "model": "qwen3-tts", "save": True, "response_format": fmt,
    })]


@pytest.mark.parametrize("status", [200, 302, 307, 401, 503])
def test_invalid_response_no_redirect_retry_or_file(tmp_path, service, status):
    service.status = status
    service.body = TOKEN.encode()
    service.headers["Location"] = "https://example.org"
    path = tmp_path / "test.wav"
    result = run("gen", "hi", "--voice", "demo", "--out", str(path), "--submit")
    assert result.exit_code != 0 and len(service.calls) == 1 and not path.exists()


def test_format_mismatch_before_network(tmp_path, service):
    result = run("gen", "hi", "--voice", "demo", "--out", str(tmp_path / "file.wav"), "--format", "mp3", "--submit")
    assert result.exit_code != 0 and not service.calls


def test_failed_request_does_not_delete_replacement(tmp_path, service, monkeypatch):
    path = tmp_path / "speech.wav"

    def replace_file(limit):
        path.unlink()
        path.write_bytes(b"user replacement")
        return b"not an audio file"

    monkeypatch.setattr(service, "read", replace_file)
    assert run("gen", "hi", "--voice", "demo", "--out", str(path), "--submit").exit_code != 0
    assert path.read_bytes() == b"user replacement"
