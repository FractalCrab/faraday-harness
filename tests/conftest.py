"""A fake Groq server, so tests need no key and no network."""

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest


def harness_command():
    binary = os.environ.get("FARADAY_TEST_BINARY")
    return [os.path.abspath(binary)] if binary else [sys.executable, "-m", "faraday_harness"]


def say(*pieces, usage=None):
    chunks = [{"choices": [{"delta": {"content": p, "reasoning": "hmm"}}]} for p in pieces]
    end = {"choices": [{"delta": {}, "finish_reason": "stop"}]}
    return 200, [*chunks, end | (usage or {}), "[DONE]"]


def call(*calls, split=False):
    """Tool calls as (name, args). With split, arguments arrive one character at a time."""
    chunks = []
    for index, (name, args) in enumerate(calls):
        args = args if isinstance(args, str) else json.dumps(args)
        pieces = list(args) if split else [args]
        first = {"index": index, "id": f"c{index}", "function": {"name": name, "arguments": ""}}
        parts = [first, *({"index": index, "function": {"arguments": p}} for p in pieces)]
        chunks += [{"choices": [{"delta": {"tool_calls": [p]}}]} for p in parts]
    end = {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}
    return 200, [*chunks, end, "[DONE]"]


class Groq:
    def __init__(self, work, state):
        self.script, self.requests = [], []
        self.work, self.state = work, state
        groq = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                groq.requests.append((dict(self.headers), json.loads(body)))
                self.reply()

            def do_GET(self):
                groq.requests.append((dict(self.headers), None))
                self.reply()

            def reply(self):
                status, body = groq.script.pop(0)
                self.send_response(status)
                if status != 200:
                    self.send_header("retry-after", "0")
                self.end_headers()
                if isinstance(body, list):
                    for item in body:
                        data = item if isinstance(item, str) else json.dumps(item)
                        self.wfile.write(f"data: {data}\n\n".encode())
                else:
                    self.wfile.write(json.dumps(body).encode())

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def run(self, *args, script=(), stdin="", key="fake-key"):
        self.script[:] = script
        self.requests.clear()
        env = os.environ | {
            "GROQ_BASE_URL": f"http://127.0.0.1:{self.server.server_port}",
            "GROQ_MY_API_KEY": key,
            "XDG_STATE_HOME": str(self.state),
        }
        env.pop("GROQ_MODEL", None)
        env.pop("EXA_API_KEY", None)
        return subprocess.run(
            [*harness_command(), *args],
            check=False, input=stdin, env=env, cwd=self.work, capture_output=True, text=True, timeout=60,
        )  # fmt: skip

    @property
    def sent(self):
        """Messages in the latest request."""
        return self.requests[-1][1]["messages"]

    @property
    def outputs(self):
        return [m["content"] for m in self.sent if m["role"] == "tool"]


@pytest.fixture(autouse=True)
def default_provider(monkeypatch):
    """Keep the developer's own provider settings out of the tests."""
    for name in ("FARADAY_PROVIDER", "OLLAMA_MODEL"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def groq(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    fake = Groq(work, tmp_path / "state")
    yield fake
    fake.server.shutdown()
    fake.server.server_close()
