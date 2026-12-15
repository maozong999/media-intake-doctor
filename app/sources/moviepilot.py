"""MoviePilot 数据源。

优先走 HTTP API，避免直读 sqlite 受表结构演进影响；
API 不可用且配置了 sqlite_path 时降级直读，只读打开。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from .. import http


class MoviePilotError(Exception):
    pass


class MoviePilot:
    def __init__(self, url: str, token: str, *, sqlite_path: str = "",
                 page_size: int = 100, max_pages: int = 20,
                 timeout: int = 15, retries: int = 2):
        self.url = url.rstrip("/")
        self.token = token
        self.sqlite_path = sqlite_path
        self.page_size = page_size
        self.max_pages = max_pages
        self.timeout = timeout
        self.retries = retries

    # ---------- API ----------

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def _api_history(self, status: int | None) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        for page in range(1, self.max_pages + 1):
            params = {"page": page, "count": self.page_size}
            if status is not None:
                params["status"] = status
            query = "&".join(f"{k}={v}" for k, v in params.items())
            url = f"{self.url}/api/v1/history/transfer?{query}"
            payload = http.get_json(url, headers=self._headers(),
                                    timeout=self.timeout, retries=self.retries)
            batch, total = _extract_list(payload)
            records.extend(batch)
            if len(batch) < self.page_size:
                break
            if total is not None and len(records) >= total:
                break
        return records

    # ---------- sqlite 兜底 ----------

    def _sqlite_history(self, status: int | None) -> list[dict[str, Any]]:
        path = Path(self.sqlite_path)
        if not path.is_file():
            raise MoviePilotError(f"sqlite 不存在：{self.sqlite_path}")
        # 只读打开，避免误写
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            sql = ("SELECT id, src, dest, title, year, seasons, episodes, status, errmsg, date, "
                   "failure_stage, retry_count, media_source, media_id, type, category "
                   "FROM transferhistory")
            args: tuple[Any, ...] = ()
            if status is not None:
                sql += " WHERE status = ?"
                args = (status,)
            sql += " ORDER BY date DESC"
            return [dict(row) for row in conn.execute(sql, args)]
        except sqlite3.Error as exc:
            raise MoviePilotError(f"读取 transferhistory 失败：{exc}") from exc
        finally:
            conn.close()

    # ---------- 对外 ----------

    def history(self, status: int | None = None) -> list[dict[str, Any]]:
        """返回整理历史。API 优先，失败降级 sqlite。"""
        if self.url and self.token:
            try:
                return self._api_history(status)
            except http.HttpError as exc:
                if not self.sqlite_path:
                    raise MoviePilotError(f"MoviePilot API 不可用：{exc}") from exc
        if self.sqlite_path:
            return self._sqlite_history(status)
        raise MoviePilotError("MoviePilot 未配置可用数据源")

    def probe(self) -> dict[str, Any]:
        """启动自检：确认能拿到数据，并返回条数。"""
        success = self.history(status=1)
        failed = self.history(status=0)
        return {"success": len(success), "failed": len(failed)}


def _extract_list(payload: Any) -> tuple[list[dict[str, Any]], int | None]:
    """兼容 MoviePilot 不同版本的返回结构。"""
    if payload is None:
        return [], None
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)], None
    if isinstance(payload, dict):
        data = payload.get("data", payload)
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)], None
        if isinstance(data, dict):
            for key in ("list", "items", "records", "results"):
                value = data.get(key)
                if isinstance(value, list):
                    total = data.get("total") or data.get("count")
                    return [item for item in value if isinstance(item, dict)], total
        for key in ("list", "items", "records", "results"):
            value = payload.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)], payload.get("total")
    return [], None