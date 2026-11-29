"""Single background worker: translations run one at a time, in order."""
import json
import queue
import shutil
import tempfile
import threading
import time
import uuid
from pathlib import Path

from sqlalchemy import select, update

from . import config, db, image, pipeline
from .db import Item, Translation
from .languages import LANGUAGES

MEDIA_DIR = config.DATA_DIR / "media"
TMP_DIR = config.DATA_DIR / "upload-tmp"      # uploads are spooled here, on the data disk
_queue: "queue.Queue[str]" = queue.Queue()
_lock = threading.Lock()
_current: str | None = None


def item_dir(item_id: str) -> Path:
    return MEDIA_DIR / item_id


def _set(*conditions, **values) -> int:
    """Update the translations matching all conditions. Returns how many changed."""
    return db.execute(update(Translation).where(*conditions).values(**values))


def enqueue(item: Item, lang_code: str) -> str:
    tid = uuid.uuid4().hex
    ext = ".png" if item.kind == "image" else ".mp4"
    db.add(Translation(id=tid, item_id=item.id, lang=lang_code, filename=tid + ext,
                       status="queued", stage="Queued", created=time.time()))
    _queue.put(tid)
    return tid


def cancel(tid: str) -> bool:
    """Cancel a queued or running translation. False if it is neither."""
    with _lock:
        if _set(Translation.id == tid, Translation.status == "queued",
                status="error", stage="Cancelled", error="Cancelled"):
            return True
        if tid != _current:
            return False
        pipeline.CANCEL.set()
        return True


def _run(tid: str) -> None:
    global _current
    with _lock:
        # Claim atomically: a translation deleted while queued is simply skipped.
        if not _set(Translation.id == tid, Translation.status == "queued",
                    status="running", stage="Starting"):
            return
        _current = tid
        pipeline.CANCEL.clear()
    row = db.get(Translation, tid)
    item = db.get(Item, row.item_id)
    d = item_dir(item.id)
    work, out = d / f"work-{tid}", d / row.filename

    def report(stage: str, progress: float) -> None:
        pipeline.check_cancelled()
        _set(Translation.id == tid, stage=stage, progress=round(progress, 3))

    try:
        lang = LANGUAGES[row.lang]
        if item.kind == "image":
            segments = image.translate_image(d / item.filename, out, lang, report)
        else:
            segments = pipeline.process(d / item.filename, work, out, lang, report)
        pipeline.check_cancelled()
        _set(Translation.id == tid, status="done", stage="Done", progress=1,
             segments=json.dumps(segments, ensure_ascii=False))
    except Exception as e:  # report any failure to the UI
        out.unlink(missing_ok=True)
        stage = "Cancelled" if isinstance(e, pipeline.Cancelled) else "Failed"
        _set(Translation.id == tid, status="error", stage=stage, error=str(e)[:500])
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
    for row in db.all_(select(Translation).where(Translation.status != "done")):
        (item_dir(row.item_id) / row.filename).unlink(missing_ok=True)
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
    _set(Translation.status.in_(("queued", "running")),
         status="error", stage="Failed", error="Server restarted while processing")
    threading.Thread(target=_worker, daemon=True).start()
