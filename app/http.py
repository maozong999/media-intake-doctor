"""HTTP 客户端：只用标准库，统一超时、重试与脱敏。

安全要点：
- 只允许 http/https。
- GET 可重试（429/5xx/网络错误），POST 一律不重试，避免重复触发写操作。
- 任何异常信息、日志、通知正文里的 URL 都先脱敏：query 全去，
  path 里像密钥的片段（SCT 开头、32 位以上十六进制）替换为 ***。
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

_SECRET_PATH = re.compile(r"(SCT[A-Za-z0-9]{8,}|[A-Za-z0-9_-]{32,})")


class HttpError(Exception):
    def __init__(self, message: str, *, status: int = 0):
        super().__init__(message)
        self.status = status


def safe_url(url: str) -> str:
    """去掉 query，脱敏 path 中的密钥片段。"""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return "(非法 URL)"
    path = _SECRET_PATH.sub("***", parts.path)
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def _check_scheme(url: str) -> None:
    scheme = urllib.parse.urlsplit(url).scheme.lower()
    if scheme not in {"http", "https"}:
        raise HttpError(f"不支持的协议：{scheme or '(空)'}")

def request(url, *, method="GET", headers=None, data=None, timeout=15, retries=2):
    _check_scheme(url)
    body = None
    json_body = False
    if data is not None:
        if isinstance(data, (bytes, bytearray)):
            body = bytes(data)
        elif isinstance(data, str):
            body = data.encode("utf-8")
        else:
            body = json.dumps(data).encode("utf-8")
            json_body = True
    attempt = 0
    while True:
        attempt += 1
        req = urllib.request.Request(url, data=body, method=method)
        for key, value in (headers or {}).items():
            req.add_header(key, value)
        if json_body:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            if method == "GET" and exc.code in (429, 500, 502, 503, 504) and attempt <= retries:
                time.sleep(min(2 ** attempt, 8))
                continue
            raise HttpError(f"{method} {safe_url(url)} 返回 {exc.code}", status=exc.code) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if method == "GET" and attempt <= retries:
                time.sleep(min(2 ** attempt, 8))
                continue
            raise HttpError(f"{method} {safe_url(url)} 连接失败：{exc.__class__.__name__}") from exc


def get_json(url, *, headers=None, timeout=15, retries=2):
    status, text = request(url, headers=headers, timeout=timeout, retries=retries)
    if not text.strip():
        raise HttpError(f"GET {safe_url(url)} 返回空响应", status=status)
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise HttpError(f"GET {safe_url(url)} 返回非 JSON", status=status) from exc


def post_json(url, payload, *, headers=None, timeout=15):
    status, text = request(url, method="POST", headers=headers, data=payload,
                           timeout=timeout, retries=0)
    if not text.strip():
        return {"status": status, "body": ""}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"status": status, "body": text[:500]}
