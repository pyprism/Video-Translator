"""Request limits, sharing, listing and login behaviour."""
import json
import threading

from fastapi import HTTPException
from starlette.formparsers import FormParser, MultiPartParser

from app import auth, config
from tests import sql
from tests.conftest import upload


def chunks(total: int):
    """A body without Content-Length."""
    for _ in range(total // 4096 + 1):
        yield b"a" * 4096


FORM = {"content-type": "application/x-www-form-urlencoded"}


def test_small_forms_are_size_limited(admin, anon):
    big = "x" * 200_000
    assert anon.post("/login", data={"password": big}).status_code == 413
    assert anon.post("/login", content=chunks(200_000), headers=FORM).status_code == 413
    r = admin.post("/admin/shares", content=chunks(200_000), headers=FORM)
    assert r.status_code == 413 and "too large" in r.json()["detail"]
    assert r.headers["x-frame-options"] == "DENY"


def test_anonymous_admin_bodies_are_not_parsed(admin, anon, monkeypatch):
    parsed = []

    def record(original):
        def parse(self):
            parsed.append(type(self).__name__)
            return original(self)
        return parse

    for parser in (FormParser, MultiPartParser):
        monkeypatch.setattr(parser, "parse", record(parser.parse))
    paths = ("/admin/shares", "/admin/items/x/title", "/admin/items/x/translate", "/admin/upload")
    for path in paths:
        assert anon.post(path, data={"item_id": "x"}).status_code == 401
        assert anon.post(path, files={"files": ("a.png", b"x")}).status_code == 401
    assert parsed == []
    admin.post("/admin/items/x/title", data={"title": "y"})
    assert parsed == ["FormParser"]      # the recorder does see real parsing


def test_upload_request_limit(admin, monkeypatch):
    monkeypatch.setattr(config, "MAX_REQUEST", 1024 * 1024)
    big = {"files": ("a.mp4", b"0" * (3 * 1024 * 1024))}
    r = admin.post("/admin/upload", files=big)
    assert r.status_code == 413 and "Upload too large" in r.json()["detail"]
    multipart = {"content-type": "multipart/form-data; boundary=b"}
    head = b'--b\r\nContent-Disposition: form-data; name="files"; filename="a.mp4"\r\n\r\n'
    r = admin.post("/admin/upload", content=iter([head, *chunks(3 * 1024 * 1024)]), headers=multipart)
    assert r.status_code == 413
    assert sql.one("SELECT * FROM items") is None


def test_partial_upload_reports_rejected_files(admin, png):
    files = [("files", ("good.png", png.read_bytes())), ("files", ("বাংলা.txt", b"x"))]
    r = admin.post("/admin/upload", files=files)
    assert r.status_code == 200
    message = json.loads(r.headers["hx-trigger"])["uploadPartial"]["message"]
    assert "1 of 2" in message and "বাংলা.txt: unsupported" in message
    assert sql.one("SELECT COUNT(*) FROM items")[0] == 1


def shared(admin, png) -> str:
    upload(admin, png, "pic.png")
    item = sql.one("SELECT * FROM items")
    admin.post("/admin/shares", data={"item_id": item["id"], "tid": ""})
    return sql.one("SELECT * FROM shares")["token"]


def test_share_head_cache_and_not_found_page(admin, anon, png):
    token = shared(admin, png)
    for path in (f"/s/{token}", f"/s/{token}/file"):
        head = anon.head(path)
        assert head.status_code == 200 and head.content == b""
        assert anon.get(path).headers["cache-control"] == "private, no-store"
    assert admin.get("/admin").headers["cache-control"] == "private, no-store"
    assert "cache-control" not in anon.get("/static/app.css").headers
    for path in ("/s/nope", "/s/nope/file"):
        r = anon.get(path)
        assert r.status_code == 404 and "text/html" in r.headers["content-type"]
        assert "Link not found" in r.text


def test_concurrent_share_creation_makes_one_link(admin, png):
    upload(admin, png, "pic.png")
    data = {"item_id": sql.one("SELECT * FROM items")["id"], "tid": ""}
    threads = [threading.Thread(target=admin.post, args=("/admin/shares",), kwargs={"data": data})
               for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sql.one("SELECT COUNT(*) FROM shares")[0] == 1


def test_revoke_removes_old_duplicates(admin, anon, png):
    token = shared(admin, png)
    row = sql.one("SELECT * FROM shares")
    sql.execute("INSERT INTO shares VALUES ('older-duplicate', ?, NULL, 0)", row["item_id"])
    admin.delete(f"/admin/shares/{token}")
    assert anon.get("/s/older-duplicate").status_code == 404


def test_pagination_and_search(admin):
    for i in range(30):
        sql.execute("INSERT INTO items VALUES (?, 'image', ?, 'original.png', 1, ?)", f"i{i}", f"photo {i:02}.png", i)
    sql.execute("INSERT INTO items VALUES ('p', 'image', '100%_sure.png', 'original.png', 1, -1)")
    first, second = admin.get("/admin").text, admin.get("/admin?page=2").text
    assert "photo 29" in first and "photo 05" not in first and "Page 1 of 2" in first
    assert "photo 05" in second and "photo 29" not in second
    assert "Page 2 of 2" in admin.get("/admin?page=999").text
    found = admin.get("/admin", params={"q": "photo 07"}).text
    assert "photo 07" in found and "photo 08" not in found
    found = admin.get("/admin", params={"q": "%_"}).text
    assert "100%_sure" in found and "photo" not in found.split('class="grid"')[1]
    assert "No titles match" in admin.get("/admin?q=zzz").text


def test_login_limit_holds_under_parallel_requests():
    results = []

    def attempt():
        try:
            results.append(auth.check_password("same", "wrong"))
        except HTTPException as e:
            results.append(e.status_code)

    threads = [threading.Thread(target=attempt) for _ in range(40)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(False) == auth.MAX_FAILURES and results.count(429) == 40 - auth.MAX_FAILURES


def test_old_login_failures_are_forgotten():
    auth._failures["gone"] = [0.0]
    auth.check_password("other", "wrong")
    assert "gone" not in auth._failures


def test_relative_paths_start_at_the_project(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("X_DIR", "data")
    assert config._path("X_DIR", "nothing") == config.ROOT / "data"
    monkeypatch.setenv("X_DIR", str(tmp_path))
    assert config._path("X_DIR", "nothing") == tmp_path.resolve()
