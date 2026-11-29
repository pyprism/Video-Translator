"""Real OCR, voices and Ollama, with nothing stubbed. Slow, so only on request:

    RUN_INTEGRATION=1 pytest tests/test_integration.py

Uses OLLAMA_URL and OLLAMA_MODEL from the environment or .env; downloads models on first use.
"""
import os

import pytest
import scipy.io.wavfile as wavfile
from dotenv import dotenv_values
from PIL import Image, ImageDraw, ImageFont

from app import config, image, pipeline
from app.languages import LANGUAGES
from tests.conftest import FONTS, _ROOT

pytestmark = pytest.mark.skipif(not os.environ.get("RUN_INTEGRATION"), reason="set RUN_INTEGRATION=1")


@pytest.fixture(autouse=True)
def real_server(monkeypatch):
    # conftest keeps .env away from the other tests, so read it here
    settings = {**dotenv_values(_ROOT / ".env"), **os.environ}
    monkeypatch.setattr(config, "OLLAMA_URL", (settings.get("OLLAMA_URL") or config.OLLAMA_URL).rstrip("/"))
    monkeypatch.setattr(config, "OLLAMA_MODEL", settings.get("OLLAMA_MODEL") or config.OLLAMA_MODEL)


def progress(stage, value):
    print(f"{value:4.0%} {stage}")


def test_picture(tmp_path):
    font = next(f for f in FONTS if os.path.exists(f))
    img = Image.new("RGB", (900, 300), "white")
    draw = ImageDraw.Draw(img)
    draw.text((40, 40), "Good morning, my friend", font=ImageFont.truetype(font, 60), fill="black")
    draw.text((40, 200), "www.example.com", font=ImageFont.truetype(font, 50), fill="black")
    img.save(tmp_path / "in.png")
    regions = image.translate_image(tmp_path / "in.png", tmp_path / "out.png", LANGUAGES["bn"], progress)
    print(regions)
    assert any(LANGUAGES["bn"].matches(r["translated"]) for r in regions)
    assert any(r["translated"] == r["text"] and "example" in r["text"] for r in regions)


def test_video(tmp_path):
    speech, rate = pipeline.Tts.synth("the weather is very nice today", LANGUAGES["en"])
    wavfile.write(tmp_path / "speech.wav", rate, speech)
    pipeline.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:size=320x240:rate=10",
                  "-i", str(tmp_path / "speech.wav"), "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                  "-c:a", "aac", str(tmp_path / "in.mp4")])
    segments = pipeline.process(tmp_path / "in.mp4", tmp_path / "work", tmp_path / "out.mp4",
                                LANGUAGES["bn"], progress)
    print(segments)
    assert segments and not any(s["skipped"] for s in segments)
    assert pipeline.has_audio(tmp_path / "out.mp4")
