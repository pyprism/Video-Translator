import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import dotenv

# Settings are read at import time, so they must be in place before `app` is imported.
# The developer's .env and exported settings must not change test results.
dotenv.load_dotenv = lambda *args, **kwargs: False
_ROOT = Path(__file__).resolve().parent.parent
for _name in re.findall(r"^#?\s*([A-Z][A-Z_]+)=", (_ROOT / ".env_example").read_text(), re.M):
    os.environ.pop(_name, None)
_DATA = tempfile.mkdtemp(prefix="vt-test-")
os.environ.update(ADMIN_PASSWORD="test-password", SECRET_KEY="test-key", DATA_DIR=_DATA,
                  PUBLIC_BASE_URL="", COOKIE_SECURE="false", FONT_PATH="", DEFAULT_LANG="bn",
                  MAX_UPLOAD_MB="50", MAX_IMAGE_MB="1", SESSION_HOURS="1")

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import auth, image, jobs, pipeline
from app.main import app
from tests import sql

UPLOAD_TMP = tempfile.tempdir      # the app points tempfile at its data folder
tempfile.tempdir = None            # keep pytest's own files out of it

HX = {"HX-Request": "true"}
FONTS = ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf"]


def pytest_sessionfinish():
    shutil.rmtree(_DATA, ignore_errors=True)


@pytest.fixture(autouse=True)
def clean_state():
    auth._failures.clear()
    yield
    # no job may outlive its test: it would run after the stubs are removed
    for row in sql.all_("SELECT id FROM translations WHERE status IN ('queued', 'running')"):
        jobs.cancel(row["id"])
    end = time.time() + 30
    while jobs._current and time.time() < end:
        time.sleep(0.05)
    sql.execute("DELETE FROM items")


@pytest.fixture
def anon():
    return TestClient(app)


@pytest.fixture
def admin():
    client = TestClient(app)
    r = client.post("/login", data={"password": "test-password"}, follow_redirects=False)
    assert r.status_code == 303
    client.headers.update(HX)
    return client


@pytest.fixture
def fake_models(monkeypatch):
    """Replace Ollama, OCR, TTS and the font download with offline stand-ins."""
    def chat(prompt, audio=None):
        if audio is not None:
            return "hello world"
        if "Bengali" in prompt:
            return "সুপ্রভাত"
        return "1. Greetings" if prompt.startswith("Translate each numbered") else "good morning"

    font = next((f for f in FONTS if Path(f).exists()), None)
    if not font:
        pytest.skip("no TrueType font available")
    monkeypatch.setattr(pipeline, "ollama_chat", chat)
    monkeypatch.setattr(pipeline.Tts, "synth",
                        lambda text, lang: (0.1 * np.ones(16000 * 5, dtype=np.float32), 16000))
    monkeypatch.setattr(image.Ocr, "read", lambda img: [([[10, 10], [150, 10], [150, 50], [10, 50]], "Hello")])
    monkeypatch.setattr(image, "font_path", lambda lang: font)


@pytest.fixture(scope="session")
def png(tmp_path_factory):
    path = tmp_path_factory.mktemp("media") / "picture.png"
    Image.new("RGB", (200, 80), "white").save(path)
    return path


@pytest.fixture(scope="session")
def video(tmp_path_factory):
    """3 s clip with a tone, silence, tone so that silence splitting has work to do."""
    path = tmp_path_factory.mktemp("media") / "clip.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10:duration=3",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=3", "-af",
                    "volume=0:enable='between(t,1,2)'", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-shortest", str(path)], check=True)
    return path


def upload(client, path: Path, name: str, lang: str = ""):
    with open(path, "rb") as f:
        return client.post("/admin/upload", files={"files": (name, f)}, data={"lang": lang})


def wait(tid: str, timeout: float = 60):
    end = time.time() + timeout
    while time.time() < end:
        row = sql.one("SELECT * FROM translations WHERE id=?", tid)
        if row["status"] in ("done", "error"):
            return row
        time.sleep(0.05)
    raise AssertionError("translation did not finish")
