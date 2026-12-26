"""One uvicorn worker. Check browser origin before parsing any request body."""

from devices import dashboard_host, selected
from starlette.datastructures import Headers
import os
from starlette.responses import JSONResponse

WORK = {"/api/iphone", "/api/iphone/confirm", "/api/iphone/discard", "/api/print", "/api/copy", "/api/scan"}


class Guard:
    def __init__(self, app, upload_limit, queues):
        self.app = app
        self.queues = queues
        self.hosts = {dashboard_host(os.environ["HPC_BIND_IP4"], os.getenv("HPC_PORT", "8784"))}
        self.upload_limit = upload_limit
        self.busy = False

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope["path"].rstrip("/")
        headers = Headers(scope=scope)
        post = scope["method"] not in ("GET", "HEAD")
        host = headers.get("host", "").lower()

        async def secured(message):
            if message["type"] == "http.response.start":
                message["headers"].extend([
                    (b"cache-control", b"no-store"),
                    (b"x-content-type-options", b"nosniff"),
                    (b"referrer-policy", b"no-referrer"),
                    (b"content-security-policy", b"default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'self'"),
                ])
            await send(message)

        async def reject(code, detail):
            await JSONResponse({"detail": detail}, status_code=code)(scope, receive, secured)

        # Health is checked on the container bridge. Other routes require a
        # known Host to prevent browser DNS rebinding. This is not authentication.
        if any(len(headers.getlist(name)) > 1 for name in
               ("host", "origin", "x-requested-with", "content-length")):
            return await reject(400, "Ambiguous request headers")
        if path != "/api/health" and host not in self.hosts:
            return await reject(400, "Use the configured Tailscale address")
        if post:
            origin = headers.get("origin")
            if headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
                return await reject(403, "Cross-site operation blocked")
            if origin is not None:
                if origin.lower() != "http://" + host:
                    return await reject(403, "Cross-origin operation blocked")
            elif headers.get("x-requested-with") != "XMLHttpRequest":
                return await reject(403, "Missing request origin")
            length = headers.get("content-length", "")
            # Shortcuts can stream a File without a declared size. Only this
            # endpoint counts raw bytes itself, including chunked transfers.
            if path == "/api/iphone":
                if length and (not length.isascii() or not length.isdigit() or len(length) > 10 or int(length) > self.upload_limit):
                    return await reject(413, "PDF too large")
            elif not length.isascii() or not length.isdigit() or len(length) > 10 or "transfer-encoding" in headers:
                return await reject(411, "Send a fixed Content-Length")
            limit = self.upload_limit + 65536 if path == "/api/print" else 16384
            if path != "/api/iphone" and int(length) > limit:
                return await reject(413, "Request too large")
        names = headers.getlist("x-hpc-queue")
        if len(names) > 1 or (names and names[0] not in self.queues):
            return await reject(400, "Unknown printer")
        token = selected.set(names[0] if names else self.queues[0])
        try:
            await self.dispatch(scope, receive, secured, reject, path, post)
        finally:
            selected.reset(token)

    async def dispatch(self, scope, receive, secured, reject, path, post):
        if path in WORK and post:
            if self.busy:
                return await reject(409, "Printer or scanner is busy. Check the queue.")
            self.busy = True
            try:
                return await self.app(scope, receive, secured)
            finally:
                self.busy = False
        await self.app(scope, receive, secured)
