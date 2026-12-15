"""HTTP 客户端：标准库实现，统一超时、重试与错误分类。

安全约束：
- 只允许 http/https。
- 不把完整 URL（可能含 token 查询参数）写进异常信息。
- 只对幂等的 GET 重试，POST 不自动重试，避免重复触发刷新或整理。
"""
from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

USER_AGENT = "media-intake-doctor/0.1 (+https://github.com/)"


class HttpError(Exception):
    """网络或协议错误，带可读分类。"""

    def __init__(self, kind: str, detail: str, status: int | None = None):
        super().__init__(f"{kind}: {detail}")
        self.kind = kind
        self.detail = detail
        self.status = status


def _safe_url(url: str) -> str:
    """去掉查询串，避免 token 泄漏到日志。"""
    parsed = urllib.parse.urlsplit(url)
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"


def request(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
    timeout: int = 15,
    retries: int = 2,
) -> tuple[int, bytes]:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in {"http", "https"}:
        raise HttpError("scheme", f"不支持的协议：{parsed.scheme}")

    data = None
    final_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if headers:
        final_headers.update(headers)
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        final_headers["Content-Type"] = "application/json"

    attempts = retries + 1 if method.upper() == "GET" else 1
    last_error: Exception | None = None

    for attempt in range(attempts):
        try:
            req = urllib.request.Request(url, data=data, headers=final_headers, method=method.upper())
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            # 4xx 不重试，5xx 可重试
            if exc.code < 500 or attempt == attempts - 1:
                raise HttpError("http", f"{exc.code} {_safe_url(url)}", exc.code) from None
            last_error = exc
        except (urllib.error.URLError, socket.timeout, TimeoutError) as exc:
            last_error = exc
            if attempt == attempts - 1:
                raise HttpError("network", f"{type(exc).__name__} {_safe_url(url)}") from None
        if attempt < attempts - 1:
            time.sleep(1.5 * (attempt + 1))

    raise HttpError("network", f"{type(last_error).__name__} {_safe_url(url)}")


def get_json(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: int = 15,
    retries: int = 2,
) -> Any:
    status, payload = request(url, headers=headers, timeout=timeout, retries=retries)
    if not payload:
        return None
    try:
        return json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HttpError("json", f"响应不是合法 JSON：{_safe_url(url)}") from exc


def post_json(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
    timeout: int = 15,
) -> tuple[int, Any]:
    status, payload = request(url, method="POST", headers=headers, body=body, timeout=timeout, retries=0)
    if not payload:
        return status, None
    try:
        return status, json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return status, None