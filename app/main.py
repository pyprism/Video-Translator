"""FastAPI app: password-protected admin library (htmx) and public share pages."""
import json
import secrets
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, FastAPI, Form, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from PIL import Image
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import auth, config, db, jobs
from .limits import BodyLimit
from .languages import LANGUAGES

VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
HERE = Path(__file__).parent
PAGE_SIZE = 24


def human_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


templates = Jinja2Templates(directory=HERE / "templates")
templates.env.filters["size"] = human_size
templates.env.filters["title_of"] = lambda name: Path(name).stem   # name without extension
templates.env.filters["date"] = lambda ts: time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))
templates.env.globals["LANGUAGES"] = LANGUAGES


def render(request: Request, template: str, status: int = 200, **ctx) -> HTMLResponse:
    return templates.TemplateResponse(request, template, ctx, status_code=status)


config.require_password()
db.init()
jobs.start()

app = FastAPI(title="Video Translator", docs_url=None, redoc_url=None, openapi_url=None)
admin = APIRouter(prefix="/admin", dependencies=[Depends(auth.require_admin)])


app.add_middleware(BodyLimit)      # added first, so the security headers below also cover its replies


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.update({
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'",
        "X-Robots-Tag": "noindex",
    })
    if request.url.path.startswith(("/admin", "/s/", "/login")):
        # nothing private, and nothing behind a revocable link, may be kept by a cache
        response.headers["Cache-Control"] = "private, no-store"
    return response


@app.exception_handler(StarletteHTTPException)
async def error_page(request: Request, exc: StarletteHTTPException):
    if request.url.path.startswith("/s/") and exc.status_code == 404:
        return render(request, "not_found.html", 404)      # visitors get a page, not JSON
    return await http_exception_handler(request, exc)


# ---------- login ----------

@app.get("/")
def home():
    return RedirectResponse("/admin")


@app.get("/login")
def login_page(request: Request):
    if auth.is_admin(request):
        return RedirectResponse("/admin")
    return render(request, "login.html")


@app.post("/login")
def login(request: Request, password: str = Form("")):
    client = request.client.host if request.client else "?"
    try:
        ok = auth.check_password(client, password)
    except HTTPException as e:
        return render(request, "login.html", e.status_code, error=e.detail)
    if not ok:
        return render(request, "login.html", 401, error="Wrong password")
    response = RedirectResponse("/admin", 303)
    response.set_cookie(auth.COOKIE, auth.new_session(), max_age=config.SESSION_HOURS * 3600,
                        httponly=True, samesite="lax", secure=config.COOKIE_SECURE)
    return response


@admin.post("/logout")
def logout():
    response = Response(headers={"HX-Redirect": "/login"})
    response.delete_cookie(auth.COOKIE)
    return response


# ---------- helpers ----------

def get_item(item_id: str):
    item = db.one("SELECT * FROM items WHERE id=?", item_id)
    if not item:
        raise HTTPException(404, "Not found")
    return item


def get_translation(tid: str):
    row = db.one("SELECT * FROM translations WHERE id=?", tid)
    if not row:
        raise HTTPException(404, "Not found")
    return row


def share_url(request: Request, token: str) -> str:
    base = config.PUBLIC_BASE_URL or str(request.base_url).rstrip("/")
    return f"{base}/s/{token}"


def find_share(item_id: str, tid: str | None):
    return db.one("SELECT * FROM shares WHERE item_id=? AND translation_id IS ?", item_id, tid)


def share_ctx(request: Request, item_id: str, tid: str | None) -> dict:
    share = find_share(item_id, tid)
    return {"item_id": item_id, "tid": tid, "token": share["token"] if share else None,
            "url": share_url(request, share["token"]) if share else None}


def translation_ctx(request: Request, item, row) -> dict:
    segments = json.loads(row["segments"] or "[]")
    return {"item": item, "t": row, "segments": segments,
            "skipped": sum(1 for s in segments if s.get("skipped")),
            "lang_name": LANGUAGES[row["lang"]].name if row["lang"] in LANGUAGES else row["lang"],
            "share": share_ctx(request, item["id"], row["id"])}


def storage_stats() -> dict:
    disk = shutil.disk_usage(config.DATA_DIR)
    library = 0
    for f in jobs.MEDIA_DIR.rglob("*"):
        try:
            if f.is_file():
                library += f.stat().st_size
        except OSError:      # the worker may remove temp files while we scan
            pass
    counts = dict(db.all_("SELECT kind, COUNT(*) FROM items GROUP BY kind"))
    return {"total": disk.total, "used": disk.used, "free": disk.free, "library": library,
            "percent": round(disk.used / disk.total * 100) if disk.total else 0,
            "videos": counts.get("video", 0), "images": counts.get("image", 0)}


# ---------- library ----------

@admin.get("")
def dashboard(request: Request, kind: str = "", q: str = "", page: int = 1):
    kind = kind if kind in ("image", "video") else ""
    q = q.strip()[:200]
    clauses, args = [], []
    if kind:
        clauses.append("kind=?")
        args.append(kind)
    if q:
        clauses.append("name LIKE ? ESCAPE '!'")
        args.append("%" + q.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    total = db.one(f"SELECT COUNT(*) FROM items {where}", *args)[0]
    pages = max(1, -(-total // PAGE_SIZE))
    page = min(max(page, 1), pages)
    items = db.all_(f"SELECT * FROM items {where} ORDER BY created DESC LIMIT ? OFFSET ?",
                    *args, PAGE_SIZE, (page - 1) * PAGE_SIZE)

    def link(**changes) -> str:
        params = {"kind": kind, "q": q, "page": page} | changes
        query = urlencode({k: v for k, v in params.items() if v and not (k == "page" and v == 1)})
        return f"/admin?{query}" if query else "/admin"

    return render(request, "dashboard.html", items=items, kind=kind, q=q, page=page, pages=pages,
                  link=link, storage=storage_stats(), default_lang=config.DEFAULT_LANG)


@admin.get("/storage")
def storage(request: Request):
    return render(request, "_storage.html", storage=storage_stats())


def save_upload(upload: UploadFile, lang: str) -> str | None:
    """Validate and store one file. Returns an error message, or None on success."""
    name = Path(upload.filename or "").name
    ext = Path(name).suffix.lower()
    if ext in IMAGE_EXT:
        kind, limit = "image", config.MAX_IMAGE
    elif ext in VIDEO_EXT:
        kind, limit = "video", config.MAX_UPLOAD
    else:
        return f"{name}: unsupported file type"
    if (upload.size or 0) > limit:
        return f"{name}: too large (max {limit // 1024 // 1024} MB)"
    if (upload.size or 0) > shutil.disk_usage(config.DATA_DIR).free:
        return f"{name}: not enough free storage"

    item_id = uuid.uuid4().hex
    d = jobs.item_dir(item_id)
    d.mkdir(parents=True)
    path = d / f"original{ext}"
    try:
        with open(path, "wb") as out:
            shutil.copyfileobj(upload.file, out, 1024 * 1024)
        if kind == "image":
            with Image.open(path) as img:
                img.verify()
        else:
            probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                    "stream=codec_type", "-of", "csv=p=0", str(path)],
                                   capture_output=True, text=True, timeout=60)
            if probe.returncode != 0 or "video" not in probe.stdout:
                raise ValueError("no video stream")
        db.execute("INSERT INTO items VALUES (?, ?, ?, ?, ?, ?)",
                   item_id, kind, name, path.name, path.stat().st_size, time.time())
    except Exception:
        shutil.rmtree(d, ignore_errors=True)
        return f"{name}: not a valid {kind}, or it could not be saved"
    if lang:
        jobs.enqueue(get_item(item_id), lang)
    return None


@admin.post("/upload")
async def upload(request: Request):
    # Parsed here (not as parameters) so the body is only read after authentication.
    async with request.form() as form:
        lang = str(form.get("lang", ""))
        if lang and lang not in LANGUAGES:
            raise HTTPException(400, "Unknown language")
        files = [f for f in form.getlist("files") if isinstance(f, UploadFile) and f.filename]
        if not files:
            raise HTTPException(400, "Choose at least one file")
        errors = [e for f in files if (e := await run_in_threadpool(save_upload, f, lang))]
    if not errors:
        return Response(headers={"HX-Refresh": "true"})
    message = "; ".join(errors)[:1000]
    if len(errors) == len(files):
        raise HTTPException(400, message)
    # Some files were saved: app.js reloads the list and then shows what was rejected.
    saved = len(files) - len(errors)
    trigger = {"uploadPartial": {"message": f"Uploaded {saved} of {len(files)} files. Not uploaded: {message}"}}
    return Response(headers={"HX-Trigger": json.dumps(trigger)})


@admin.get("/items/{item_id}")
def item_page(request: Request, item_id: str):
    item = get_item(item_id)
    rows = db.all_("SELECT * FROM translations WHERE item_id=? ORDER BY created DESC", item_id)
    return render(request, "item.html", item=item, default_lang=config.DEFAULT_LANG,
                  translations=[translation_ctx(request, item, r) for r in rows],
                  share=share_ctx(request, item_id, None))


def file_response(item, filename: str, download_name: str, download: bool) -> FileResponse:
    path = jobs.item_dir(item["id"]) / filename
    if not path.is_file():
        raise HTTPException(404, "Not found")
    return FileResponse(path, filename=download_name,
                        content_disposition_type="attachment" if download else "inline")


def translated_name(item, row) -> str:
    return f"{Path(item['name']).stem}_{row['lang']}{Path(row['filename']).suffix}"


@admin.get("/items/{item_id}/file")
def item_file(item_id: str, download: bool = False):
    item = get_item(item_id)
    return file_response(item, item["filename"], item["name"], download)


@admin.post("/items/{item_id}/title")
def rename_item(item_id: str, title: str = Form("")):
    item = get_item(item_id)
    # The title becomes the download file name, so drop path separators and control characters.
    title = "".join(c for c in title if c.isprintable() and c not in "/\\").strip()[:200].strip()
    if not title:
        raise HTTPException(400, "Title cannot be empty")
    db.execute("UPDATE items SET name=? WHERE id=?", title + Path(item["filename"]).suffix, item_id)
    return Response(headers={"HX-Refresh": "true"})


@admin.post("/items/{item_id}/translate")
def translate(item_id: str, lang: str = Form(...)):
    item = get_item(item_id)
    if lang not in LANGUAGES:
        raise HTTPException(400, "Unknown language")
    jobs.enqueue(item, lang)
    return Response(headers={"HX-Refresh": "true"})


@admin.delete("/items/{item_id}")
def delete_item(item_id: str):
    get_item(item_id)
    # One statement, so the worker cannot claim a translation between check and delete.
    if not db.execute("DELETE FROM items WHERE id=? AND NOT EXISTS "
                      "(SELECT 1 FROM translations WHERE item_id=? AND status='running')", item_id, item_id):
        raise HTTPException(409, "A translation is running. Delete it after it finishes.")
    shutil.rmtree(jobs.item_dir(item_id), ignore_errors=True)
    return Response(headers={"HX-Redirect": "/admin"})


# ---------- translations ----------

@admin.get("/translations/{tid}")
def translation_card(request: Request, tid: str):
    row = get_translation(tid)
    return render(request, "_translation.html", **translation_ctx(request, get_item(row["item_id"]), row))


@admin.get("/translations/{tid}/file")
def translation_file(tid: str, download: bool = False):
    row = get_translation(tid)
    if row["status"] != "done":
        raise HTTPException(409, "Output not ready")
    item = get_item(row["item_id"])
    return file_response(item, row["filename"], translated_name(item, row), download)


@admin.post("/translations/{tid}/cancel")
def cancel_translation(tid: str):
    get_translation(tid)
    if not jobs.cancel(tid):
        raise HTTPException(409, "This translation is not queued or running")
    return Response(headers={"HX-Refresh": "true"})


@admin.delete("/translations/{tid}")
def delete_translation(tid: str):
    row = get_translation(tid)
    if not db.execute("DELETE FROM translations WHERE id=? AND status != 'running'", tid):
        raise HTTPException(409, "This translation is running. Cancel it or wait until it finishes.")
    (jobs.item_dir(row["item_id"]) / row["filename"]).unlink(missing_ok=True)
    return Response(headers={"HX-Refresh": "true"})


# ---------- sharing ----------

@admin.post("/shares")
def create_share(request: Request, item_id: str = Form(...), tid: str = Form("")):
    get_item(item_id)
    if tid:
        row = get_translation(tid)
        if row["item_id"] != item_id or row["status"] != "done":
            raise HTTPException(409, "Output not ready")
    # One statement, so a double click cannot create two links for the same file.
    db.execute("INSERT INTO shares SELECT ?, ?, ?, ? WHERE NOT EXISTS "
               "(SELECT 1 FROM shares WHERE item_id=? AND translation_id IS ?)",
               secrets.token_urlsafe(16), item_id, tid or None, time.time(), item_id, tid or None)
    return render(request, "_share.html", share=share_ctx(request, item_id, tid or None))


@admin.delete("/shares/{token}")
def delete_share(request: Request, token: str):
    share = db.one("SELECT * FROM shares WHERE token=?", token)
    if not share:
        raise HTTPException(404, "Not found")
    # every link to this file, including duplicates made by older versions
    db.execute("DELETE FROM shares WHERE item_id=? AND translation_id IS ?",
               share["item_id"], share["translation_id"])
    return render(request, "_share.html", share=share_ctx(request, share["item_id"], share["translation_id"]))


# ---------- public (no account) ----------

def resolve_share(token: str):
    """Returns (item, filename, download name) for exactly the one shared file."""
    share = db.one("SELECT * FROM shares WHERE token=?", token)
    if not share:
        raise HTTPException(404, "This link does not exist or was revoked")
    item = get_item(share["item_id"])
    if not share["translation_id"]:
        return item, item["filename"], item["name"]
    row = get_translation(share["translation_id"])
    return item, row["filename"], translated_name(item, row)


@app.api_route("/s/{token}", methods=["GET", "HEAD"])
def shared_page(request: Request, token: str):
    item, _, _ = resolve_share(token)
    return render(request, "share.html", kind=item["kind"], name=item["name"], token=token)


@app.api_route("/s/{token}/file", methods=["GET", "HEAD"])
def shared_file(token: str, download: bool = False):
    item, filename, name = resolve_share(token)
    return file_response(item, filename, name, download)


app.include_router(admin)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
