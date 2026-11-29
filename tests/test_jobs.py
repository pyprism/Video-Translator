"""Cancelling, restarting and partly failed translations."""
import json
import threading

import numpy as np
import pytest
from PIL import Image

from app import config, image, jobs, pipeline
from app.languages import LANGUAGES
from tests import sql
from tests.conftest import UPLOAD_TMP, upload, wait


def only(table):
    return sql.one(f"SELECT * FROM {table}")


def test_cancel_running_and_queued(admin, png, fake_models, monkeypatch):
    started = threading.Event()

    def slow(prompt, audio=None):
        started.set()
        assert pipeline.CANCEL.wait(30)
        raise pipeline.Cancelled("Cancelled")

    monkeypatch.setattr(pipeline, "ollama_chat", slow)
    upload(admin, png, "pic.png", lang="en")
    first = only("translations")["id"]
    assert started.wait(30)
    item = only("items")["id"]
    admin.post(f"/admin/items/{item}/translate", data={"lang": "bn"})
    second = sql.one("SELECT id FROM translations WHERE id != ?", first)["id"]
    assert "Cancel</button>" in admin.get(f"/admin/translations/{second}").text

    assert admin.post(f"/admin/translations/{second}/cancel").status_code == 200
    assert admin.post(f"/admin/translations/{first}/cancel").status_code == 200
    for tid in (first, second):
        row = wait(tid)
        assert (row["status"], row["stage"]) == ("error", "Cancelled")
    assert admin.post(f"/admin/translations/{first}/cancel").status_code == 409
    assert admin.delete(f"/admin/items/{item}").status_code == 200


def test_restart_removes_leftovers_only(admin, png):
    upload(admin, png, "pic.png")
    item = only("items")["id"]
    d = jobs.item_dir(item)
    for tid, status in (("half", "running"), ("good", "done")):
        sql.execute("INSERT INTO translations (id, item_id, lang, filename, status, stage, created) "
                   "VALUES (?, ?, 'en', ?, ?, 'x', 0)", tid, item, f"{tid}.png", status)
        (d / f"{tid}.png").write_bytes(b"x")
    (d / "work-half").mkdir()
    jobs.TMP_DIR.mkdir(exist_ok=True)
    (jobs.TMP_DIR / "spooled").write_bytes(b"x")
    jobs.clean_leftovers()
    assert sorted(p.name for p in d.iterdir()) == ["good.png", "original.png"]
    assert not jobs.TMP_DIR.exists()
    jobs.TMP_DIR.mkdir()


def test_uploads_are_spooled_on_the_data_disk():
    assert UPLOAD_TMP == str(jobs.TMP_DIR) and jobs.TMP_DIR.parent == config.DATA_DIR


def duration(path) -> float:
    return pipeline.probe_duration(path)


def test_long_speech_extends_the_video(admin, video, fake_models, monkeypatch):
    # 10 s of speech for a 3 s clip: still too long at the fastest speed
    monkeypatch.setattr(pipeline.Tts, "synth",
                        lambda text, lang: (0.1 * np.ones(16000 * 10, dtype=np.float32), 16000))
    upload(admin, video, "clip.mp4", lang="en")
    done = wait(only("translations")["id"])
    assert done["status"] == "done", done["error"]
    out = jobs.item_dir(done["item_id"]) / done["filename"]
    assert duration(out) > duration(video) + 1


def test_short_speech_keeps_the_length_and_copies_video(admin, video, fake_models, monkeypatch):
    monkeypatch.setattr(pipeline.Tts, "synth",
                        lambda text, lang: (0.1 * np.ones(4000, dtype=np.float32), 16000))
    upload(admin, video, "clip.mp4", lang="en")
    done = wait(only("translations")["id"])
    assert done["status"] == "done", done["error"]
    assert duration(jobs.item_dir(done["item_id"]) / done["filename"]) == pytest.approx(3, abs=0.2)


def test_untranslatable_segments_are_retried_and_reported(admin, video, fake_models, monkeypatch, tmp_path):
    wav_segments = [(0.0, 1.0), (2.0, 3.0)]
    monkeypatch.setattr(pipeline, "speech_segments", lambda wav, dur: wav_segments)
    heard = iter(["first", "second"])
    calls = []

    def chat(prompt, audio=None):
        if audio is not None:
            return next(heard)
        calls.append(prompt.rsplit("TEXT:\n", 1)[1])
        return "সুপ্রভাত" if calls[-1] == "first" else "still english"

    monkeypatch.setattr(pipeline, "ollama_chat", chat)
    upload(admin, video, "clip.mp4", lang="bn")
    done = wait(only("translations")["id"])
    assert done["status"] == "done", done["error"]
    assert calls == ["first"] + ["second"] * pipeline.TRANSLATE_TRIES
    assert [s["skipped"] for s in json.loads(done["segments"])] == [False, True]
    assert "1 of 2 parts could not be translated" in admin.get(f"/admin/translations/{done['id']}").text


@pytest.mark.parametrize("codec,pix,copy", [("libx264", "yuv420p", True), ("libx264", "yuv444p", False),
                                            ("mpeg4", "yuv420p", False)])
def test_only_browser_safe_video_is_copied(tmp_path, codec, pix, copy):
    path = tmp_path / "v.mp4"
    pipeline.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=64x64:duration=1",
                  "-c:v", codec, "-pix_fmt", pix, str(path)])
    assert pipeline.can_copy_video(path) is copy


def test_addresses_and_names_are_left_alone(monkeypatch):
    prompts = []

    def chat(prompt, audio=None):
        prompts.append(prompt)
        assert prompt.startswith("Translate each numbered"), "only prompts that say to keep names"
        return "1. Nokia\n2. সুপ্রভাত" if len(prompts) == 1 else "1. Nokia"

    monkeypatch.setattr(pipeline, "ollama_chat", chat)
    texts = ["www.example.com", "Nokia", "info@example.com", "Good morning", "https://a.b/c @handle"]
    assert image.translate_blocks(texts, LANGUAGES["bn"]) == [
        (None, False), (None, False), (None, False), ("সুপ্রভাত", False), (None, False)]
    assert len(prompts) == 2 and not any("example" in p for p in prompts)


@pytest.mark.parametrize("label", ["Fresh milk", "Cloves"])
def test_short_labels_echoed_once_are_still_translated(monkeypatch, label):
    replies = iter([f"1. {label}", "1. অনুবাদ"] if label == "Fresh milk" else [f"1. {label}", "অনুবাদ"])
    monkeypatch.setattr(pipeline, "ollama_chat", lambda p, audio=None: next(replies))
    assert image.translate_blocks([label], LANGUAGES["bn"]) == [("অনুবাদ", False)]


def test_glossary_words_are_never_taken_for_names(monkeypatch):
    monkeypatch.setattr(pipeline, "ollama_chat", lambda p, audio=None: "1. Cloves" if "numbered" in p else "Cloves")
    assert image.translate_blocks(["Cloves"], LANGUAGES["bn"]) == [(None, True)]


def test_failed_blocks_are_marked(monkeypatch):
    echo = "this whole sentence came back unchanged"
    monkeypatch.setattr(pipeline, "ollama_chat",
                        lambda p, audio=None: f"1. {echo}" if p.startswith("Translate each") else echo)
    assert image.translate_blocks([echo], LANGUAGES["bn"]) == [(None, True)]
    assert image.translate_blocks([echo], LANGUAGES["en"]) == [(None, False)]     # already English


@pytest.mark.parametrize("ink,background", [((0, 0, 0, 255), 255), ((255, 255, 255, 255), 32)])
def test_transparent_pictures_stay_readable(tmp_path, ink, background):
    img = Image.new("RGBA", (40, 20), (0, 0, 0, 0))
    img.paste(ink, (10, 5, 20, 15))
    img.save(tmp_path / "t.png")
    arr = image.load_image(tmp_path / "t.png")
    assert arr[0, 0].tolist() == [background] * 3
    assert arr[10, 15].tolist() == list(ink[:3])


def test_rotated_jpeg_stays_rotated(tmp_path):
    exif = Image.Exif()
    exif[0x0112] = 6                                   # rotate 90 degrees on display
    Image.new("RGB", (40, 20), "white").save(tmp_path / "r.jpg", exif=exif)
    assert image.load_image(tmp_path / "r.jpg").shape[:2] == (40, 20)
