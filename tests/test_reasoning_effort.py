"""Settings defaults, ZT_REASONING_EFFORT parsing, and HTTP 400 fallback for reasoning_effort."""

from __future__ import annotations

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from zotero_translate.model_client import ModelCallError
from zotero_translate.model_client import ModelClient
from zotero_translate.model_client import check_connection
from zotero_translate.settings import DEFAULT_ARGON_MODEL
from zotero_translate.settings import DEFAULT_BUILTIN_NAME
from zotero_translate.settings import DEFAULT_MODEL
from zotero_translate.settings import ModelSettings
from zotero_translate.settings import SettingsError
from zotero_translate.settings import load_argon_settings
from zotero_translate.settings import load_model_settings
from zotero_translate.settings import load_profile_settings

MESSAGES = [{"role": "user", "content": "hello"}]


def _write_env(path: Path, extra: str = "") -> Path:
    path.write_text(
        "OPENAI_BASE_URL=http://127.0.0.1:9/v1\n"
        "OPENAI_API_KEY=sk-test-key\n"
        "AI_DEFAULT_MODEL=gpt-5-mini\n"
        + extra,
        encoding="utf-8",
    )
    return path


def test_default_model_and_builtin_profile_names():
    assert DEFAULT_MODEL == "gpt-5-mini"
    assert DEFAULT_ARGON_MODEL == "gpt-5"
    assert DEFAULT_BUILTIN_NAME == "Default"
    assert ModelSettings.reasoning_effort == "high"


@pytest.mark.parametrize(
    "line, expected",
    [
        ("", "high"),
        ("ZT_REASONING_EFFORT=\n", "high"),
        ("ZT_REASONING_EFFORT=   \n", "high"),
        ("ZT_REASONING_EFFORT=low\n", "low"),
        ("ZT_REASONING_EFFORT=MEDIUM\n", "medium"),
        ('ZT_REASONING_EFFORT=" High "\n', "high"),
        ("ZT_REASONING_EFFORT=none\n", None),
        ("ZT_REASONING_EFFORT=OFF\n", None),
    ],
)
def test_zt_reasoning_effort_settings_parsing(tmp_path, line, expected):
    env_file = _write_env(tmp_path / "model.env", line)
    assert load_model_settings(env_file).reasoning_effort == expected
    assert load_argon_settings(env_file).reasoning_effort == expected
    assert load_profile_settings(env_file).flash.reasoning_effort == expected


@pytest.mark.parametrize("bad", ["minimal", "xhigh", "0", "false", "auto"])
def test_invalid_zt_reasoning_effort_raises_settings_error(tmp_path, bad):
    env_file = _write_env(tmp_path / "model.env", f"ZT_REASONING_EFFORT={bad}\n")
    with pytest.raises(SettingsError, match="ZT_REASONING_EFFORT"):
        load_model_settings(env_file)


def test_body_includes_configured_effort_and_omits_when_none(tmp_path):
    medium_env = _write_env(tmp_path / "medium.env", "ZT_REASONING_EFFORT=medium\n")
    none_env = _write_env(tmp_path / "none.env", "ZT_REASONING_EFFORT=none\n")

    medium_client = ModelClient(load_model_settings(medium_env))
    none_client = ModelClient(load_model_settings(none_env))
    try:
        medium_body = medium_client._body(MESSAGES)
        none_body = none_client._body(MESSAGES)
    finally:
        medium_client.close()
        none_client.close()

    assert medium_body["reasoning_effort"] == "medium"
    assert "reasoning_effort" not in none_body


class _ReasoningRejectingServer:
    """Minimal OpenAI-compatible server with configurable HTTP 400 handling."""

    def __init__(self, error_body: dict | None = None, error_status: int = 400, reply_text: str = "ok"):
        self.error_body = error_body or {
            "error": {"message": "Unknown parameter: 'reasoning_effort'", "type": "invalid_request_error"}
        }
        self.error_status = error_status
        self.reply_text = reply_text
        self.requests: list[dict] = []
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None

    @property
    def base_url(self) -> str:
        assert self._server is not None
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}/v1"

    def __enter__(self) -> _ReasoningRejectingServer:
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
                with parent._lock:
                    parent.requests.append(body)
                if "reasoning_effort" in body:
                    payload = json.dumps(parent.error_body).encode("utf-8")
                    self.send_response(parent.error_status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                payload = json.dumps(
                    {"choices": [{"message": {"content": parent.reply_text}}]}
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()


@pytest.mark.parametrize(
    "error_body",
    [
        {"error": {"message": "Unknown parameter: 'reasoning_effort'"}},
        {"detail": [{"type": "extra_forbidden", "loc": ["body", "reasoning_effort"]}]},
        {"error": "Unsupported parameter: REASONING_EFFORT"},
    ],
    ids=["unknown-parameter", "extra-forbidden", "uppercase-unsupported"],
)
def test_http_400_mentioning_reasoning_effort_strips_and_retries_immediately(
    tmp_path, caplog, error_body
):
    with _ReasoningRejectingServer(error_body=error_body) as server:
        # max_retries=0 proves the fallback retry does not consume a failure attempt.
        settings = ModelSettings(
            base_url=server.base_url,
            api_key="sk-test",
            model="some-compatible-model",
            max_retries=0,
            cache_dir=tmp_path / "cache",
        )
        client = ModelClient(settings)
        try:
            with caplog.at_level(logging.WARNING):
                first = client.complete([{"role": "user", "content": "first"}])
                second = client.complete([{"role": "user", "content": "second"}])
        finally:
            client.close()

    assert first == "ok" and second == "ok"
    assert client.retry_count == 0
    assert client.request_count == 3
    assert len(server.requests) == 3
    assert server.requests[0]["reasoning_effort"] == "high"
    assert "reasoning_effort" not in server.requests[1]
    assert "reasoning_effort" not in server.requests[2]
    assert "reasoning_effort" in caplog.text


def test_http_400_without_reasoning_effort_does_not_disable_it(tmp_path):
    with _ReasoningRejectingServer(error_body={"error": {"message": "invalid prompt"}}) as server:
        settings = ModelSettings(
            base_url=server.base_url,
            api_key="sk-test",
            model="some-compatible-model",
            max_retries=1,
            retry_backoff_seconds=0.01,
        )
        client = ModelClient(settings)
        try:
            with pytest.raises(ModelCallError):
                client.complete(MESSAGES)
            assert "reasoning_effort" in client._body(MESSAGES)
        finally:
            client.close()

    assert len(server.requests) == 2
    assert all("reasoning_effort" in req for req in server.requests)


def test_check_connection_falls_back_when_endpoint_rejects_reasoning_effort():
    with _ReasoningRejectingServer(reply_text='{"ok": true}') as server:
        settings = ModelSettings(
            base_url=server.base_url,
            api_key="sk-test",
            model="some-compatible-model",
        )
        check = check_connection(settings)

    assert check.ok is True
    assert check.result == "succeeded"
    assert len(server.requests) == 2
    assert "reasoning_effort" in server.requests[0]
    assert "reasoning_effort" not in server.requests[1]
