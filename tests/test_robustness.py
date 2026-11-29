"""Broken or unusual input, and pages left open while things change elsewhere."""
import subprocess

import numpy as np
import pytest
from PIL import Image

from app import pipeline
from tests import sql
from tests.conftest import upload, wait


def test_video_without_a_duration_is_translated(admin, tmp_path, fake_models):
    path = tmp_path / "recording.mkv"
    with open(path, "wb") as out:      # written to a pipe, so ffmpeg cannot go back to store the length
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10:duration=3",
                        "-f", "lavfi", "-i", "sine=frequency=440:duration=3", "-c:v", "libx264",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", "-f", "matroska", "-"], stdout=out, check=True)
    with pytest.raises(ValueError):
        pipeline.probe_duration(path)
    upload(admin, path, "recording.mkv", lang="en")
    done = wait(sql.one("SELECT id FROM translations")["id"])
    assert done["status"] == "done", done["error"]


def test_truncated_picture_is_rejected(admin, tmp_path):
    whole = tmp_path / "whole.jpg"
    noise = np.random.default_rng(0).integers(0, 255, (200, 200, 3), dtype=np.uint8)
    Image.fromarray(noise).save(whole)
    cut = tmp_path / "cut.jpg"
    cut.write_bytes(whole.read_bytes()[:whole.stat().st_size // 3])
    assert upload(admin, cut, "cut.jpg").status_code == 400
    assert sql.one("SELECT * FROM items") is None
    assert upload(admin, whole, "whole.jpg").status_code == 200


def test_polling_a_deleted_translation_stops(admin, anon):
    r = admin.get("/admin/translations/gone")
    assert (r.status_code, r.text) == (286, "")
    assert admin.get("/admin/translations/gone", headers={"HX-Request": ""}).status_code == 404
