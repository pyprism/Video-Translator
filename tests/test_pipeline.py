import asyncio
import json
import sys
import threading
import time
import types

import httpx
import numpy as np
import pytest

from app import config, glossary, image, pipeline
from app.languages import LANGUAGES


def test_script_validation():
    assert LANGUAGES["bn"].matches("নমস্কার")
    assert not LANGUAGES["bn"].matches("hello")
    assert LANGUAGES["en"].matches("hello")
    assert not LANGUAGES["en"].matches("নমস্কার 123 !")
    assert set(LANGUAGES) == {"bn", "en"}
    assert LANGUAGES["bn"].tts_model == "facebook/mms-tts-ben"


def test_speed_up_keeps_volume(tmp_path):
    """Sped-up speech must stay in float range, not come back as raw 16-bit integers."""
    sr = 16000
    tone = (0.5 * np.sin(np.linspace(0, 2 * np.pi * 440, sr))).astype(np.float32)
    out = pipeline.fit_to_slot(tone, sr, 0.8, tmp_path / "fit")
    assert len(out) < len(tone)
    assert 0.3 < np.abs(out).max() <= 1.0


def test_speech_segments_skip_silence(video, tmp_path):
    wav = tmp_path / "a.wav"
    pipeline.extract_audio(video, wav)
    segments = pipeline.speech_segments(wav, 3.0)
    assert segments and segments[0][0] == 0.0 and segments[-1][1] <= 3.0


def test_glossary_hints_only_matching_terms():
    bn = glossary.hint("Add two Cloves and some mace.", LANGUAGES["bn"])
    assert "clove = লবঙ্গ" in bn and "mace = জয়ত্রী" in bn and "cumin" not in bn
    assert "লবঙ্গ = clove" in glossary.hint("কফিতে লবঙ্গের গুঁড়া", LANGUAGES["en"])
    assert glossary.hint("A grimace in the glovebox", LANGUAGES["bn"]) == ""


def test_translate_prompt_includes_glossary(monkeypatch):
    prompts = []
    monkeypatch.setattr(pipeline, "ollama_chat", lambda p, audio=None: prompts.append(p) or "লবঙ্গ")
    pipeline.translate("one clove", "", LANGUAGES["bn"])
    assert "clove = লবঙ্গ" in prompts[0]


@pytest.mark.parametrize("text,found", [
    ("আদালত খোলা", False), ("আদায় করা হবে", False), ("আদা কুচি", True), ("আদার রস।", True),
    ("আদাটাও দিন", True), ("এক চামচ আদা-রসুন", True), ("কাঁচাআদা", False),
])
def test_glossary_matches_whole_bengali_words(text, found):
    assert ("আদা = ginger" in glossary.hint(text, LANGUAGES["en"])) is found


def ollama(monkeypatch, handler):
    monkeypatch.setattr(pipeline, "_transport", httpx.MockTransport(handler))
    monkeypatch.setattr(pipeline, "RETRY_DELAYS", (0, 0))
    pipeline.CANCEL.clear()


def reply(*words):
    lines = [json.dumps({"message": {"content": w}, "done": False}) for w in words]
    return httpx.Response(200, content="\n".join([*lines, json.dumps({"done": True})]).encode())


def test_ollama_reads_the_stream_and_sends_audio(monkeypatch, tmp_path):
    seen = []
    ollama(monkeypatch, lambda request: seen.append(json.loads(request.content)) or reply("Hello ", "world "))
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"abc")
    assert pipeline.ollama_chat("p", wav) == "Hello world"
    assert seen[0]["stream"] is True and seen[0]["messages"][0]["images"] == ["YWJj"]


def test_ollama_retries_temporary_errors(monkeypatch):
    attempts = []

    def flaky(request):
        attempts.append(1)
        if len(attempts) == 1:
            raise httpx.ConnectError("down", request=request)
        if len(attempts) == 2:
            return httpx.Response(503)
        return reply("ok")

    ollama(monkeypatch, flaky)
    assert pipeline.ollama_chat("p") == "ok" and len(attempts) == 3


@pytest.mark.parametrize("status,attempts", [(404, 1), (500, 3)])
def test_ollama_gives_up(monkeypatch, status, attempts):
    seen = []
    ollama(monkeypatch, lambda request: seen.append(1) or httpx.Response(status))
    with pytest.raises(httpx.HTTPStatusError):
        pipeline.ollama_chat("p")
    assert len(seen) == attempts


def test_ollama_call_can_be_cancelled(monkeypatch):
    async def hang(request):
        await asyncio.sleep(60)

    ollama(monkeypatch, hang)
    threading.Timer(0.2, pipeline.CANCEL.set).start()
    started = time.monotonic()
    try:
        with pytest.raises(pipeline.Cancelled):
            pipeline.ollama_chat("p")
        assert time.monotonic() - started < 5
    finally:
        pipeline.CANCEL.clear()


def test_ocr_wrapper_passes_settings(monkeypatch):
    made = []

    class Reader:
        def __init__(self, languages, **options):
            made.append((languages, options))

        def readtext(self, img, paragraph):
            return [[[[0, 0], [1, 0], [1, 1], [0, 1]], "word"]]

    monkeypatch.setitem(sys.modules, "easyocr", types.SimpleNamespace(Reader=Reader))
    monkeypatch.setattr(image.Ocr, "_reader", None)
    for _ in range(2):
        assert image.Ocr.read(np.zeros((2, 2, 3)))[0][1] == "word"
    assert made == [(config.OCR_LANGS, {"gpu": False, "verbose": False})]


def test_tts_wrapper_loads_each_voice_once(monkeypatch):
    import torch
    loaded = []

    class Tokenizer:
        @staticmethod
        def from_pretrained(name):
            return lambda text, return_tensors: {"input_ids": torch.zeros((1, len(text)), dtype=torch.long)}

    class Model:
        config = types.SimpleNamespace(sampling_rate=16000)

        @classmethod
        def from_pretrained(cls, name):
            loaded.append(name)
            return cls()

        def eval(self):
            return self

        def __call__(self, input_ids):
            return types.SimpleNamespace(waveform=torch.ones((1, 8)))

    monkeypatch.setitem(sys.modules, "transformers",
                        types.SimpleNamespace(AutoTokenizer=Tokenizer, VitsModel=Model))
    monkeypatch.setattr(pipeline.Tts, "_models", {})
    for _ in range(2):
        audio, rate = pipeline.Tts.synth("hello", LANGUAGES["bn"])
    assert (len(audio), rate, loaded) == (8, 16000, ["facebook/mms-tts-ben"])
    assert len(pipeline.Tts.synth("h", LANGUAGES["bn"])[0]) == 0
