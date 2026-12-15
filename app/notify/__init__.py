"""通知：Server酱 / 通用 Webhook。全部走 POST，失败不影响主流程。"""
from __future__ import annotations

import urllib.parse
import urllib.request
from typing import Any

from .. import http


class Notifier:
    def __init__(self, kind: str, *, key: str = "", webhook_url: str = "",
                 timeout: int = 15):
        self.kind = kind
        self.key = key
        self.webhook_url = webhook_url
        self.timeout = timeout

    @property
    def enabled(self) -> bool:
        return self.kind in {"serverchan", "webhook"}

    def send(self, title: str, body: str) -> tuple[bool, str]:
        if not self.enabled:
            return False, "未启用通知"
        try:
            if self.kind == "serverchan":
                return self._serverchan(title, body)
            return self._webhook(title, body)
        except http.HttpError as exc:
            return False, str(exc)
        except OSError as exc:
            return False, f"{type(exc).__name__}"

    def _serverchan(self, title: str, body: str) -> tuple[bool, str]:
        """SendKey 形如 SCTxxxx；sctp 开头为 Server酱³ 新版地址。"""
        key = self.key.strip()
        if key.startswith("sctp"):
            url = f"https://{key}.push.ft07.com/send"
        else:
            url = f"https://sctapi.ftqq.com/{key}.send"

        payload = urllib.parse.urlencode({"title": title[:32], "desp": body}).encode("utf-8")
        req = urllib.request.Request(
            url, data=payload, method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            text = resp.read().decode("utf-8", "replace")
        compact = text.replace(" ", "")
        ok = '"code":0' in compact or '"errno":0' in compact
        return ok, text[:200]

    def _webhook(self, title: str, body: str) -> tuple[bool, str]:
        status, _ = http.post_json(
            self.webhook_url,
            body={"title": title, "content": body, "source": "media-intake-doctor"},
            timeout=self.timeout,
        )
        return 200 <= status < 300, f"HTTP {status}"


def build(cfg: Any) -> Notifier:
    return Notifier(cfg.type, key=cfg.key, webhook_url=cfg.webhook_url)