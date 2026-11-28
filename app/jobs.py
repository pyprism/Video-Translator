"""Single background worker: translations run one at a time, in order."""
import json
import queue
import shutil
import tempfile
import threading
import time
import uuid
from pathlib import Path

from . import config, db, image, pipeline
from .languages import LANGUAGES

MEDIA_DIR = config.DATA_DIR / "media"
TMP_DIR = config.DATA_DIR / "upload-tmp"      # uploads are spooled here, on the data disk
_queue: "queue.Queue[str]" = queue.Queue()
_lock = threading.Lock()
_current: str | None = None


def item_dir(item_id: str) -> Path:
    return MEDIA_DIR / item_id


def enqueue(item, lang_code: str) -> str:
    tid = uuid.uuid4().hex
    ext = ".png" if item["kind"] == "image" else ".mp4"
    db.execute("INSERT INTO translations (id, item_id, lang, filename, status, stage, created) "
               "VALUES (?, ?, ?, ?, 'queued', 'Queued', ?)", tid, item["id"], lang_code, tid + ext, time.time())
    _queue.put(tid)
    return tid


def cancel(tid: str) -> bool:
    """Cancel a queued or running translation. False if it is neither."""
    with _lock:
        if db.execute("UPDATE translations SET status='error', stage='Cancelled', error='Cancelled' "
                      "WHERE id=? AND status='queued'", tid):
            return True
        if tid != _current:
            return False
        pipeline.CANCEL.set()
        return True


def _run(tid: str) -> None:
    global _current
    with _lock:
        # Claim atomically: a translation deleted while queued is simply skipped.
        if not db.execute("UPDATE translations SET status='running', stage='Starting' "
                          "WHERE id=? AND status='queued'", tid):
            return
        _current = tid
        pipeline.CANCEL.clear()
    row = db.one("SELECT t.*, i.kind, i.filename AS source FROM translations t "
                 "JOIN items i ON i.id = t.item_id WHERE t.id=?", tid)
    d = item_dir(row["item_id"])
    work, out = d / f"work-{tid}", d / row["filename"]

    def update(stage: str, progress: float) -> None:
        pipeline.check_cancelled()
        db.execute("UPDATE translations SET stage=?, progress=? WHERE id=?", stage, round(progress, 3), tid)

    try:
        lang = LANGUAGES[row["lang"]]
        if row["kind"] == "image":
            segments = image.translate_image(d / row["source"], out, lang, update)
        else:
            segments = pipeline.process(d / row["source"], work, out, lang, update)
        pipeline.check_cancelled()
        db.execute("UPDATE translations SET status='done', stage='Done', progress=1, segments=? WHERE id=?",
                   json.dumps(segments, ensure_ascii=False), tid)
    except Exception as e:  # report any failure to the UI
        out.unlink(missing_ok=True)
        stage = "Cancelled" if isinstance(e, pipeline.Cancelled) else "Failed"
        db.execute("UPDATE translations SET status='error', stage=?, error=? WHERE id=?",
                   stage, str(e)[:500], tid)
    finally:
        shutil.rmtree(work, ignore_errors=True)
        with _lock:
            _current = None
            pipeline.CANCEL.clear()


def _worker() -> None:
    while True:
        tid = _queue.get()
        try:
            _run(tid)
        except Exception as e:  # never let the worker thread die
            print(f"worker error for {tid}: {e}")


def clean_leftovers() -> None:
    """Remove what an interrupted run left behind. Finished files are never touched."""
    for row in db.all_("SELECT item_id, filename FROM translations WHERE status != 'done'"):
        (item_dir(row["item_id"]) / row["filename"]).unlink(missing_ok=True)
    for work in MEDIA_DIR.glob("*/work-*"):
        shutil.rmtree(work, ignore_errors=True)
    for part in (config.DATA_DIR / "fonts").glob("*.part"):
        part.unlink(missing_ok=True)
    shutil.rmtree(TMP_DIR, ignore_errors=True)


def start() -> None:
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    clean_leftovers()
    TMP_DIR.mkdir(exist_ok=True)
    tempfile.tempdir = str(TMP_DIR)
    db.execute("UPDATE translations SET status='error', stage='Failed', "
               "error='Server restarted while processing' WHERE status IN ('queued', 'running')")
    threading.Thread(target=_worker, daemon=True).start()
