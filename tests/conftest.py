import http.server
import json
import threading

import pytest

from minifleet.config import Config


@pytest.fixture
def cfg_data(tmp_path):
    return {
        "defaults": {"key": "~/.ssh/test_key", "state_dir": str(tmp_path / "state")},
        "nodes": {
            "mini-01": {"host": "192.0.2.1", "user": "llm"},
            "mini-02": {"host": "192.0.2.2", "user": "llm"},
            "mini-11": {"host": "192.0.2.11", "user": "llm", "local_port": 12011},
        },
        "monitor": {"host": [{"name": "controller", "kind": "local", "model_port": 11434}]},
        "projects": {"dir": str(tmp_path / "projects")},
    }


@pytest.fixture
def cfg(cfg_data, tmp_path):
    return Config(cfg_data, str(tmp_path / "fleet.toml"))


class FakeOllama(http.server.ThreadingHTTPServer):
    """Answers like an Ollama server: /api/version, /api/tags, /v1/models, and a streamed chat completion."""

    daemon_threads = True

    def __init__(self, name, models=("gpt-oss:20b",)):
        self.name, self.models, self.requests = name, list(models), []
        super().__init__(("127.0.0.1", 0), FakeHandler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def port(self):
        return self.server_address[1]


class FakeHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def reply(self, obj):
        data = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/api/version":
            return self.reply({"version": "0.0.1"})
        if self.path == "/api/tags":
            return self.reply({"models": [{"name": m} for m in self.server.models]})
        if self.path == "/v1/models":
            return self.reply({"object": "list", "data": [{"id": m} for m in self.server.models]})
        self.send_error(404)

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.server.requests.append(json.loads(body))
        chunks = [f'data: {{"backend": "{self.server.name}", "n": {i}}}\n\n'.encode() for i in range(3)] + [b"data: [DONE]\n\n"]
        data = b"".join(chunks)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def fake_ollama():
    servers = []

    def make(name, models=("gpt-oss:20b",)):
        s = FakeOllama(name, models)
        servers.append(s)
        return s

    yield make
    for s in servers:
        s.shutdown()
        s.server_close()
