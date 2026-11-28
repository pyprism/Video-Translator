import time

import pytest

from app import auth
from tests.conftest import HX


@pytest.mark.parametrize("method,path", [
    ("get", "/admin"), ("get", "/admin/storage"), ("get", "/admin/items/x"), ("get", "/admin/items/x/file"),
    ("get", "/admin/translations/x"), ("get", "/admin/translations/x/file"),
])
def test_admin_pages_redirect_to_login(anon, method, path):
    r = anon.request(method, path, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


@pytest.mark.parametrize("method,path", [
    ("post", "/admin/upload"), ("post", "/admin/shares"), ("post", "/admin/items/x/translate"),
    ("delete", "/admin/items/x"), ("delete", "/admin/translations/x"), ("delete", "/admin/shares/x"),
])
def test_admin_writes_need_login(anon, method, path):
    assert anon.request(method, path).status_code == 401
    r = anon.request(method, path, headers=HX)
    assert r.status_code == 401 and r.headers["hx-redirect"] == "/login"


def test_old_public_api_is_gone(anon):
    assert anon.post("/api/jobs").status_code == 404
    assert anon.post("/api/image").status_code == 404


def test_wrong_password_and_rate_limit(anon):
    for _ in range(auth.MAX_FAILURES):
        assert anon.post("/login", data={"password": "nope"}).status_code == 401
    assert anon.post("/login", data={"password": "test-password"}).status_code == 429


def test_login_logout(admin):
    assert admin.get("/admin").status_code == 200
    assert admin.get("/login", follow_redirects=False).status_code == 307
    assert admin.post("/admin/logout").headers["hx-redirect"] == "/login"
    del admin.headers["HX-Request"]
    assert admin.get("/admin", follow_redirects=False).status_code == 303


def test_forged_and_expired_cookies(anon):
    past = str(int(time.time()) - 1)
    for value in ("9999999999.bad", "garbage", f"{past}.{auth._sign(past)}", "9999999999.é"):
        anon.cookies.clear()
        cookie = f"{auth.COOKIE}={value}".encode()
        assert anon.get("/admin", headers={"cookie": cookie}, follow_redirects=False).status_code == 303


def test_cross_site_form_post_rejected(admin):
    del admin.headers["HX-Request"]
    assert admin.post("/admin/logout").status_code == 403


def test_security_headers(anon):
    headers = anon.get("/login").headers
    assert headers["x-frame-options"] == "DENY"
    assert "default-src 'self'" in headers["content-security-policy"]
