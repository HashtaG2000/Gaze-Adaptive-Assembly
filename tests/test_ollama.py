"""Ollama client against a fake local server: request format, every kind of failure, model test call."""
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from gaze_app.engines.ollama_engine import OllamaClient
from gaze_app.entities.ports import LLMError
from gaze_app.memory.config_store import load_config


class _FakeOllama(BaseHTTPRequestHandler):
    status, reply, seen = 200, b"{}", []

    def do_POST(self):  # noqa: N802
        _FakeOllama.seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(self.status)
        self.send_header("Content-Length", str(len(self.reply)))
        self.end_headers()
        self.wfile.write(self.reply)

    def log_message(self, *a):
        pass


@pytest.fixture
def client():
    srv = HTTPServer(("127.0.0.1", 0), _FakeOllama)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    _FakeOllama.status, _FakeOllama.seen = 200, []
    yield OllamaClient(load_config().llm.ollama.model_copy(update={"port": srv.server_port, "timeout_s": 5}))
    srv.shutdown()
    srv.server_close()


def content(text):
    return json.dumps({"message": {"content": text}}).encode()


def test_request_format_and_reply(client):
    _FakeOllama.reply = content('{"a": 1}')
    assert client.complete_json("PROMPT", {"type": "object"}, {}) == '{"a": 1}'
    sent = _FakeOllama.seen[-1]
    assert sent["format"] == {"type": "object"} and sent["stream"] is False and sent["think"] is False
    assert sent["messages"] == [{"role": "user", "content": "PROMPT"}]
    assert sent["options"]["num_predict"] == client.cfg.num_predict and sent["options"]["temperature"] == 0


@pytest.mark.parametrize("status, reply", [
    (500, b'{"error": "CUDA error"}'), (200, b"garbage"), (200, b'{"unexpected": true}'), (200, b"[]"),
    (200, content("")), (404, b'{"error": "model not found"}'),
])
def test_every_failure_is_an_llm_error(client, status, reply):
    _FakeOllama.status, _FakeOllama.reply = status, reply
    with pytest.raises(LLMError):
        client.complete_json("p", {}, {})


def test_prepare_checks_that_the_model_answers(client):
    _FakeOllama.reply = content('{"ready": true}')
    client.prepare()
    _FakeOllama.reply = content("I am ready!")
    with pytest.raises(LLMError, match="JSON"):
        client.prepare()


def test_ollama_not_running():
    with socket.socket() as s:                       # a port nobody listens on
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    dead = OllamaClient(load_config().llm.ollama.model_copy(update={"port": port, "load_timeout_s": 10}))
    with pytest.raises(LLMError, match="not running"):
        dead.prepare()
