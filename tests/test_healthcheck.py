import os
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from app import config, healthcheck

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("host, expected", [
    ("0.0.0.0", "127.0.0.1"), ("::", "[::1]"), ("192.168.1.5", "192.168.1.5"), ("localhost", "localhost")])
def test_url_follows_host_and_port(monkeypatch, host, expected):
    monkeypatch.setattr(config, "HOST", host)
    monkeypatch.setattr(config, "PORT", 9001)
    assert healthcheck.url() == f"http://{expected}:9001/login"


class Ok(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


def check(port: int) -> int:
    env = os.environ | {"HOST": "0.0.0.0", "PORT": str(port), "HTTP_PROXY": "http://127.0.0.1:9"}
    return subprocess.run([sys.executable, "-m", "app.healthcheck"], cwd=ROOT, env=env,
                          capture_output=True, check=False).returncode


def test_command_succeeds_only_when_the_server_answers():
    with HTTPServer(("127.0.0.1", 0), Ok) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            assert check(server.server_port) == 0
        finally:
            server.shutdown()
    with socket.socket() as unused:          # bound but not listening
        unused.bind(("127.0.0.1", 0))
        assert check(unused.getsockname()[1]) != 0
