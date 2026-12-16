"""网页控制台单元测试：鉴权、会话、配置回写、HTTP 路由。"""
from __future__ import annotations

import http.cookiejar
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import config as config_mod  # noqa: E402
from app.web import server as web_server  # noqa: E402
from app.web.app import WebApp  # noqa: E402
from app.web.auth import (AuthError, LoginThrottle, SessionStore,  # noqa: E402
                          hash_password, verify_password)

PASSWORD = "testpass123"


def make_config(base: str, *, web_enabled: bool = True) -> str:
    path = os.path.join(base, "config.toml")
    Path(path).write_text(f'''
library_roots = ["{base}/lib"]
state_dir = "{base}/state"
report_dir = "{base}/report"
log_dir = "{base}/log"
dry_run = true

[moviepilot]
enabled = false

[emby]
enabled = false

[web]
enabled = {"true" if web_enabled else "false"}
bind = "127.0.0.1"
port = 8080
password_hash = "{hash_password(PASSWORD)}"

[[jobs]]
name = "intake"
schedule = "10 7 * * *"
enabled = true
''', encoding="utf-8")
    Path(base, "lib").mkdir(parents=True, exist_ok=True)
    return path
class AuthTest(unittest.TestCase):
    def test_hash_roundtrip(self):
        hashed = hash_password(PASSWORD)
        self.assertTrue(hashed.startswith("pbkdf2_sha256$"))
        self.assertTrue(verify_password(PASSWORD, hashed))
        self.assertFalse(verify_password("wrong", hashed))

    def test_reject_short_password(self):
        with self.assertRaises(AuthError):
            hash_password("short")

    def test_session_tamper(self):
        store = SessionStore(b"k" * 32, hours=1)
        token, data = store.issue("admin")
        self.assertEqual(store.verify(token)["u"], "admin")
        self.assertIsNone(store.verify(token + "x"))
        self.assertIsNone(store.verify(""))
        self.assertTrue(data["csrf"])

    def test_throttle_lock(self):
        throttle = LoginThrottle(max_failures=2, lockout_seconds=60)
        self.assertEqual(throttle.locked_for("1.1.1.1"), 0)
        throttle.fail("1.1.1.1")
        throttle.fail("1.1.1.1")
        self.assertGreater(throttle.locked_for("1.1.1.1"), 0)
        throttle.reset("1.1.1.1")
        self.assertEqual(throttle.locked_for("1.1.1.1"), 0)
class WebAppTest(unittest.TestCase):
    def setUp(self):
        self.base = tempfile.mkdtemp(prefix="mid-web-")
        self.cfg_path = make_config(self.base)
        self.cfg = config_mod.load(self.cfg_path)
        self.app = WebApp(self.cfg, self.cfg_path, None)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.base, ignore_errors=True)

    def test_login_flow(self):
        token, error, locked = self.app.login("1.1.1.1", "wrong")
        self.assertIsNone(token)
        self.assertEqual(error, "口令错误")
        token, error, _ = self.app.login("1.1.1.1", PASSWORD)
        self.assertTrue(token)
        self.assertEqual(error, "")
        self.assertEqual(self.app.session(token)["u"], "admin")

    def test_login_lockout(self):
        for _ in range(self.cfg.web.max_login_failures):
            self.app.login("2.2.2.2", "wrong")
        token, _, locked = self.app.login("2.2.2.2", PASSWORD)
        self.assertIsNone(token)
        self.assertGreater(locked, 0)

    def test_save_form_roundtrip(self):
        ok, message = self.app.save_form({
            "library_roots": f"{self.base}/lib",
            "window_days": "5",
            "dry_run": "on",
            "job_intake_schedule": "30 6 * * *",
            "job_intake_enabled": "on",
            "notify_type": "none",
        })
        self.assertTrue(ok, message)
        reloaded = config_mod.load(self.cfg_path)
        self.assertEqual(reloaded.window_days, 5)
        self.assertEqual(reloaded.jobs[0].schedule, "30 6 * * *")

    def test_save_form_rejects_bad_schedule(self):
        ok, message = self.app.save_form({
            "library_roots": f"{self.base}/lib",
            "job_intake_schedule": "0 8 * * 1",
            "job_intake_enabled": "on",
        })
        self.assertFalse(ok)
        self.assertIn("schedule", message)
        # 校验失败不能留下半截配置
        self.assertEqual(config_mod.load(self.cfg_path).jobs[0].schedule, "10 7 * * *")

    def test_set_password(self):
        ok, message = self.app.set_password("newpass1234", "newpass1234")
        self.assertTrue(ok, message)
        self.assertTrue(self.app.login("3.3.3.3", "newpass1234")[0])
        self.assertFalse(self.app.set_password("a", "b")[0])
class ServerTest(unittest.TestCase):
    """真起一个端口，验证登录、CSRF、页面与安全响应头。"""

    @classmethod
    def setUpClass(cls):
        cls.base = tempfile.mkdtemp(prefix="mid-srv-")
        cls.cfg_path = make_config(cls.base)
        cfg = config_mod.load(cls.cfg_path)
        cls.app = WebApp(cfg, cls.cfg_path, None)
        cls.httpd = web_server.serve(cls.app)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        import shutil
        cls.httpd.shutdown()
        cls.httpd.server_close()
        shutil.rmtree(cls.base, ignore_errors=True)

    def setUp(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))
        self.base_url = f"http://127.0.0.1:{self.port}"

    def _get(self, path):
        try:
            resp = self.opener.open(self.base_url + path)
            return resp.status, resp.read().decode(), dict(resp.headers)
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode(), dict(exc.headers)

    def _post(self, path, data):
        body = urllib.parse.urlencode(data).encode()
        try:
            resp = self.opener.open(urllib.request.Request(self.base_url + path, data=body))
            return resp.status, resp.read().decode()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode()

    def _login(self):
        self._post("/login", {"password": PASSWORD})
        _, html, _ = self._get("/config")
        return html.split('name="csrf" value="')[1].split('"')[0]

    def test_requires_login(self):
        # 未登录访问首页会被 303 到登录页，urllib 自动跟随
        status, html, _ = self._get("/")
        self.assertEqual(status, 200)
        self.assertIn("登录控制台", html)
        self.assertNotIn("最近体检", html)

    def test_login_page_headers(self):
        status, html, headers = self._get("/login")
        self.assertEqual(status, 200)
        self.assertIn("口令", html)
        self.assertEqual(headers.get("X-Frame-Options"), "DENY")
        self.assertIn("default-src 'none'", headers.get("Content-Security-Policy", ""))

    def test_pages_after_login(self):
        self._login()
        for path, needle in (("/", "概览"), ("/jobs", "intake"), ("/config", "MoviePilot"),
                             ("/reports", "报告")):
            status, html, _ = self._get(path)
            self.assertEqual(status, 200, path)
            self.assertIn(needle, html, path)

    def test_csrf_required(self):
        self._login()
        status, _ = self._post("/config", {"csrf": "bad", "library_roots": "/tmp"})
        self.assertEqual(status, 403)

    def test_healthz(self):
        status, body, _ = self._get("/healthz")
        self.assertEqual(status, 200)
        self.assertEqual(body, "ok")

    def test_unknown_path(self):
        self._login()
        self.assertEqual(self._get("/nope")[0], 404)
        self.assertEqual(self._get("/reports/evil")[0], 404)
# __END__