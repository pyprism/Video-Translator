import io

from app import jobs
from tests import sql
from tests.conftest import upload, wait


def only(table):
    return sql.one(f"SELECT * FROM {table}")


def test_dashboard_shows_storage(admin):
    page = admin.get("/admin").text
    assert "available" in page and "used on disk" in page
    assert "used by library" in admin.get("/admin/storage").text


def test_upload_browse_view_delete(admin, png):
    assert upload(admin, png, "pic.png").headers["hx-refresh"] == "true"
    item = only("items")
    assert '<span class="name">pic</span>' in admin.get("/admin?kind=image").text
    assert '<span class="name">pic</span>' not in admin.get("/admin?kind=video").text
    assert admin.get(f"/admin/items/{item['id']}").status_code == 200
    r = admin.get(f"/admin/items/{item['id']}/file?download=true")
    assert r.content == png.read_bytes() and "attachment" in r.headers["content-disposition"]

    assert admin.delete(f"/admin/items/{item['id']}").status_code == 200
    assert not jobs.item_dir(item["id"]).exists()
    assert admin.get(f"/admin/items/{item['id']}").status_code == 404


def test_rejects_bad_uploads(admin, tmp_path):
    for name, content in [("a.txt", b"x"), ("a.png", b"not a png"), ("a.mp4", b"not a video"),
                          ("big.png", b"0" * (2 * 1024 * 1024))]:
        path = tmp_path / name
        path.write_bytes(content)
        assert upload(admin, path, name).status_code == 400, name
    assert admin.post("/admin/upload", data={"lang": ""}).status_code == 400
    assert admin.post("/admin/upload", data={"lang": "zzz"},
                      files={"files": ("a.png", io.BytesIO(b"x"))}).status_code == 400
    assert only("items") is None


def test_names_are_escaped(admin, png):
    upload(admin, png, "<b>x.png")
    assert "<b>x" not in admin.get("/admin").text


def test_translate_image_and_share(admin, anon, png, fake_models):
    upload(admin, png, "pic.png", lang="en")
    t = only("translations")
    assert wait(t["id"])["status"] == "done"
    assert "Greetings" in admin.get(f"/admin/translations/{t['id']}").text
    output = admin.get(f"/admin/translations/{t['id']}/file")
    assert output.headers["content-type"] == "image/png"

    r = admin.post("/admin/shares", data={"item_id": t["item_id"], "tid": t["id"]})
    token = only("shares")["token"]
    assert f"/s/{token}" in r.text
    admin.post("/admin/shares", data={"item_id": t["item_id"], "tid": t["id"]})
    assert len(sql.all_("SELECT * FROM shares")) == 1

    assert anon.get(f"/s/{token}").status_code == 200
    assert anon.get(f"/s/{token}/file").content == output.content
    partial = anon.get(f"/s/{token}/file", headers={"Range": "bytes=0-9"})
    assert partial.status_code == 206 and len(partial.content) == 10

    assert admin.delete(f"/admin/shares/{token}").status_code == 200
    assert anon.get(f"/s/{token}").status_code == 404
    assert anon.get(f"/s/{token}/file").status_code == 404


def test_share_original_and_delete_cascades(admin, anon, png):
    upload(admin, png, "pic.png")
    item = only("items")
    admin.post("/admin/shares", data={"item_id": item["id"], "tid": ""})
    token = only("shares")["token"]
    assert anon.get(f"/s/{token}/file").content == png.read_bytes()
    admin.delete(f"/admin/items/{item['id']}")
    assert anon.get(f"/s/{token}").status_code == 404
    assert only("shares") is None


def test_translate_video(admin, video, fake_models):
    upload(admin, video, "clip.mp4")
    item = only("items")
    assert admin.post(f"/admin/items/{item['id']}/translate", data={"lang": "en"}).status_code == 200
    t = only("translations")
    done = wait(t["id"])
    assert done["status"] == "done", done["error"]
    assert "good morning" in done["segments"]
    r = admin.get(f"/admin/translations/{t['id']}/file?download=true")
    assert "clip_en.mp4" in r.headers["content-disposition"]
    assert not list(jobs.item_dir(item["id"]).glob("work-*"))
    assert "<video" in admin.get(f"/admin/items/{item['id']}").text

    assert admin.delete(f"/admin/translations/{t['id']}").status_code == 200
    assert not (jobs.item_dir(item["id"]) / t["filename"]).exists()


def test_translate_video_to_bengali(admin, video, fake_models):
    upload(admin, video, "clip.mp4", lang="bn")
    done = wait(only("translations")["id"])
    assert done["status"] == "done", done["error"]
    assert "সুপ্রভাত" in done["segments"]


def test_failed_translation_reports_error(admin, png, fake_models, monkeypatch):
    monkeypatch.setattr("app.image.Ocr.read", lambda img: [])
    upload(admin, png, "pic.png", lang="en")
    t = only("translations")
    assert wait(t["id"])["status"] == "error"
    assert "No text found" in admin.get(f"/admin/translations/{t['id']}").text
    assert admin.get(f"/admin/translations/{t['id']}/file").status_code == 409
    assert admin.post("/admin/shares", data={"item_id": t["item_id"], "tid": t["id"]}).status_code == 409


def test_cannot_delete_while_running(admin, png):
    upload(admin, png, "pic.png")
    item = only("items")
    sql.execute("INSERT INTO translations (id, item_id, lang, filename, status, stage, created) "
               "VALUES ('r', ?, 'spa', 'r.png', 'running', 'x', 0)", item["id"])
    assert admin.delete(f"/admin/items/{item['id']}").status_code == 409
    assert admin.delete("/admin/translations/r").status_code == 409
    assert only("items") is not None


def test_unknown_language(admin, png):
    upload(admin, png, "pic.png")
    item = only("items")
    assert admin.post(f"/admin/items/{item['id']}/translate", data={"lang": "zzz"}).status_code == 400


def test_edit_title(admin, anon, png):
    upload(admin, png, "pic.png")
    item = only("items")
    url = f"/admin/items/{item['id']}/title"
    assert admin.post(url, data={"title": "  ডা. রহিম / talk\n "}).headers["hx-refresh"] == "true"
    assert only("items")["name"] == "ডা. রহিম  talk.png"
    assert "ডা. রহিম  talk" in admin.get("/admin").text
    admin.post("/admin/shares", data={"item_id": item["id"], "tid": ""})
    token = only("shares")["token"]
    assert "ডা. রহিম  talk</h1>" in anon.get(f"/s/{token}").text
    assert "filename*=utf-8''" in anon.get(f"/s/{token}/file?download=true").headers["content-disposition"]
    assert admin.post(url, data={"title": " / "}).status_code == 400
    assert anon.post(url, data={"title": "x"}).status_code == 401
