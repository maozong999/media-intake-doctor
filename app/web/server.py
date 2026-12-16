from __future__ import annotations

import hmac
import logging
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from ..config import JOB_NAMES
from . import pages
from .app import WebApp

log = logging.getLogger("intake.web")

COOKIE = "mid_session"
MAX_BODY = 256 * 1024
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
                               "form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
class Handler(BaseHTTPRequestHandler):
    server_version = "intake-web"
    sys_version = ""
    app: WebApp = None  # type: ignore[assignment]

    def log_message(self, fmt: str, *args: Any) -> None:
        log.info("%s %s", self.address_string(), fmt % args)

    # ---------- 响应 ----------

    def _send(self, status: int, body: str, *, content_type: str = "text/html; charset=utf-8",
              extra: dict[str, str] | None = None) -> None:
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        for key, value in SECURITY_HEADERS.items():
            self.send_header(key, value)
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _redirect(self, location: str, *, cookie: str = "") -> None:
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        for key, value in SECURITY_HEADERS.items():
            self.send_header(key, value)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()

    def _cookie(self, token: str, *, clear: bool = False) -> str:
        if clear:
            return f"{COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
        max_age = self.app.cfg.web.session_hours * 3600
        secure = " Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
        return f"{COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}{secure}"

    # ---------- 会话 ----------

    def _token(self) -> str:
        raw = self.headers.get("Cookie", "")
        for part in raw.split(";"):
            name, _, value = part.strip().partition("=")
            if name == COOKIE:
                return value
        return ""

    def _session(self) -> dict | None:
        return self.app.session(self._token())

    def _ip(self) -> str:
        forwarded = self.headers.get("X-Forwarded-For", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
        return self.client_address[0]
# ---------- GET ----------

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)

        if path == "/healthz":
            self._send(HTTPStatus.OK, "ok", content_type="text/plain; charset=utf-8")
            return

        session = self._session()
        if path == "/login":
            if session:
                self._redirect("/")
                return
            self._send(HTTPStatus.OK, pages.render.login_page(version=pages_version()))
            return

        if not session:
            self._redirect("/login")
            return

        csrf = str(session.get("csrf") or "")
        version = pages_version()

        if path == "/":
            self._send(HTTPStatus.OK, pages.dashboard(
                self.app.cfg, version=version, csrf=csrf, status=self.app.status()))
            return

        if path == "/reports":
            self._send(HTTPStatus.OK, pages.report_list(self.app.cfg, version=version))
            return

        if path.startswith("/reports/"):
            kind = path.split("/", 2)[2]
            if kind not in pages.KIND_LABELS:
                self._send(HTTPStatus.NOT_FOUND, "未知报告类型", content_type="text/plain; charset=utf-8")
                return
            filename = (query.get("file") or [""])[0]
            self._send(HTTPStatus.OK, pages.report_view(
                self.app.cfg, kind, version=version, filename=filename))
            return

        if path == "/jobs":
            self._send(HTTPStatus.OK, pages.jobs_page(
                self.app.cfg, version=version, csrf=csrf, status=self.app.status()))
            return

        if path == "/config":
            self._send(HTTPStatus.OK, pages.config_page(
                self.app.cfg, version=version, csrf=csrf,
                env_overrides=self.app.env_overrides()))
            return

        self._send(HTTPStatus.NOT_FOUND, "页面不存在", content_type="text/plain; charset=utf-8")
# ---------- POST ----------

    def _form(self) -> dict[str, str]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        if length > MAX_BODY:
            return {}
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        parsed = parse_qs(raw, keep_blank_values=True)
        return {key: values[0] for key, values in parsed.items() if values}

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path.rstrip("/") or "/"
        form = self._form()

        if path == "/login":
            token, error, locked = self.app.login(self._ip(), form.get("password", ""))
            if not token:
                self._send(HTTPStatus.UNAUTHORIZED, pages.render.login_page(
                    error=error, locked=locked, version=pages_version()))
                return
            self._redirect("/", cookie=self._cookie(token))
            return

        session = self._session()
        if not session:
            self._redirect("/login")
            return

        # 所有写操作都校验 CSRF，避免第三方页面代提交
        if not hmac.compare_digest(str(session.get("csrf") or ""), form.get("csrf", "")):
            self._send(HTTPStatus.FORBIDDEN, "CSRF 校验失败，请刷新页面重试",
                       content_type="text/plain; charset=utf-8")
            return

        if path == "/logout":
            self._redirect("/login", cookie=self._cookie("", clear=True))
            return

        if path == "/jobs/run":
            ok, message = self.app.run_job(form.get("name", ""), self._ip())
            self._send(HTTPStatus.OK, pages.jobs_page(
                self.app.cfg, version=pages_version(), csrf=str(session.get("csrf")),
                status=self.app.status(), flash=message, flash_ok=ok))
            return

        if path == "/jobs/toggle":
            ok, message = self.app.toggle_job(form.get("name", ""), self._ip())
            self._send(HTTPStatus.OK, pages.jobs_page(
                self.app.cfg, version=pages_version(), csrf=str(session.get("csrf")),
                status=self.app.status(), flash=message, flash_ok=ok))
            return

        if path == "/config":
            ok, message = self.app.save_form(form)
            self._send(HTTPStatus.OK, pages.config_page(
                self.app.cfg, version=pages_version(), csrf=str(session.get("csrf")),
                flash=message, flash_ok=ok, env_overrides=self.app.env_overrides()))
            return

        if path == "/config/password":
            ok, message = self.app.set_password(
                form.get("new_password", ""), form.get("confirm_password", ""))
            self._send(HTTPStatus.OK, pages.config_page(
                self.app.cfg, version=pages_version(), csrf=str(session.get("csrf")),
                flash=message, flash_ok=ok, env_overrides=self.app.env_overrides()))
            return

        self._send(HTTPStatus.NOT_FOUND, "页面不存在", content_type="text/plain; charset=utf-8")
def pages_version() -> str:
    from ..report import VERSION
    return VERSION


def serve(app: WebApp) -> ThreadingHTTPServer:
    """按配置启动网页控制台，返回已绑定的 server 实例。"""
    Handler.app = app
    bind = app.cfg.web.bind
    port = app.cfg.web.port
    httpd = ThreadingHTTPServer((bind, port), Handler)
    httpd.daemon_threads = True
    log.info("web console listening on http://%s:%s", bind, port)
    return httpd


def run(app: WebApp) -> None:
    httpd = serve(app)
    try:
        httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
