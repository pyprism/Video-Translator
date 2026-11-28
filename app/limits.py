"""Reject oversized or unauthenticated request bodies before anything parses them."""
import shutil

from fastapi import HTTPException, Request
from starlette.responses import JSONResponse

from . import auth, config

UPLOAD_PATH = "/admin/upload"
FORM_LIMIT = 64 * 1024          # every other form is a few short fields
MULTIPART_SLACK = 1024 * 1024   # boundaries and part headers around the files


class BodyLimit:
    """Pure ASGI middleware, so streamed (chunked) bodies can be counted as they arrive."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD", "OPTIONS"):
            return await self.app(scope, receive, send)

        request, path = Request(scope), scope["path"]
        # FastAPI reads form fields before running dependencies, so check the session here too.
        if path.startswith("/admin") and not auth.is_admin(request):
            headers = {"HX-Redirect": "/login"} if request.headers.get("hx-request") else None
            return await JSONResponse({"detail": "Login required"}, 401, headers)(scope, receive, send)

        upload = path == UPLOAD_PATH
        limit = config.MAX_REQUEST + MULTIPART_SLACK if upload else FORM_LIMIT
        too_large = (f"Upload too large (max {config.MAX_REQUEST // 1024 // 1024} MB per upload)"
                     if upload else "Request too large")
        length = request.headers.get("content-length", "")
        if length.isdigit():
            if int(length) > limit:
                return await JSONResponse({"detail": too_large}, 413)(scope, receive, send)
            if upload and int(length) > shutil.disk_usage(config.DATA_DIR).free:
                return await JSONResponse({"detail": "Not enough free storage"}, 413)(scope, receive, send)

        received = 0

        async def counted():
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > limit:
                raise HTTPException(413, too_large)
            return message

        await self.app(scope, counted, send)
