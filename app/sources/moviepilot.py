"""MoviePilot 数据源：优先 HTTP API，失败时只读降级直读 sqlite。

降级条件放宽到「任何异常」：旧实现只在 HttpError 时降级，
遇到 JSON 结构变化、超时、DNS 失败就直接整轮失败，太脆。
sqlite 一律以 mode=ro 打开，绝不写库。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .. import clock, http

API_PATH = "/api/v1/history/transfer"
SQL_COLUMNS = ("id", "src", "dest", "title", "year", "type", "seasons",
               "episodes", "status", "date", "errmsg", "retry_count", "stage")


class MoviePilotError(Exception):
    pass


def _extract_list(payload: Any) -> tuple[list[dict[str, Any]], int | None]:
    """兼容多种返回结构，返回 (列表, 总数)。"""
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)], None
    if not isinstance(payload, dict):
        return [], None

    data = payload.get("data", payload)
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)], None
    if isinstance(data, dict):
        for key in ("list", "items", "results", "records"):
            batch = data.get(key)
            if isinstance(batch, list):
                total = data.get("total")
                try:
                    total = int(total) if total is not None else None
                except (TypeError, ValueError):
                    total = None
                return [item for item in batch if isinstance(item, dict)], total
    return [], None


def _record_time(record: dict[str, Any]):
    """解析记录时间，统一到本工具时区；解析不出返回 None。"""
    raw = record.get("date") or record.get("create_time") or record.get("time")
    if not raw:
        return None
    text = str(raw).strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                parsed = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        else:
            return None
    return clock.to_local(parsed)


class MoviePilot:
    def __init__(self, url: str, token: str, *, sqlite_path: str = "",
                 page_size: int = 100, max_pages: int = 20,
                 timeout: int = 15, retries: int = 2):
        self.url = url.rstrip("/")
        self.token = token
        self.sqlite_path = sqlite_path
        self.page_size = max(1, page_size)
        self.max_pages = max(1, max_pages)
        self.timeout = timeout
        self.retries = retries
        # 数据源降级/截断说明，由调用方并入报告，避免「静默少查」
        self.notes: list[str] = []

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}

    def _api(self, window_days: int = 0) -> list[dict[str, Any]]:
        """按页拉取。记录按时间倒序，翻到早于窗口的页就停，避免无谓翻页。"""
        collected: list[dict[str, Any]] = []
        cutoff = None
        if window_days > 0:
            cutoff = clock.now() - timedelta(days=window_days + 1)
        for page in range(1, self.max_pages + 1):
            url = (f"{self.url}{API_PATH}?page={page}&count={self.page_size}")
            payload = http.get_json(url, headers=self._headers(),
                                    timeout=self.timeout, retries=self.retries)
            batch, total = _extract_list(payload)
            if not batch:
                break
            collected.extend(batch)
            if total is not None and len(collected) >= total:
                break
            if len(batch) < self.page_size:
                break
            if cutoff is not None:
                stamps = [stamp for stamp in (_record_time(item) for item in batch)
                          if stamp is not None]
                if stamps and max(stamps) < cutoff:
                    break
        else:
            # 翻到 max_pages 仍未结束：说明窗口内记录比上限多，必须显式告知
            self.notes.append(
                f"MoviePilot 记录超过翻页上限（{self.max_pages} 页 × {self.page_size} 条），"
                "本轮只核对了较新部分，可调大 moviepilot.max_pages"
            )
        return collected

    def _sqlite(self) -> list[dict[str, Any]]:
        path = Path(self.sqlite_path)
        if not path.is_file():
            raise MoviePilotError(f"sqlite 不存在：{self.sqlite_path}")
        try:
            conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
        except sqlite3.Error as exc:
            raise MoviePilotError(f"打开 sqlite 失败：{exc}") from exc
        conn.row_factory = sqlite3.Row
        try:
            columns = [row[1] for row in conn.execute("PRAGMA table_info(transferhistory)")]
            if not columns:
                raise MoviePilotError("transferhistory 表不存在")
            select = ", ".join(f'"{c}"' for c in SQL_COLUMNS if c in columns)
            rows = conn.execute(
                f"SELECT {select} FROM transferhistory ORDER BY rowid DESC LIMIT 5000"
            ).fetchall()
            return [dict(row) for row in rows]
        except sqlite3.Error as exc:
            raise MoviePilotError(f"读取 transferhistory 失败：{exc}") from exc
        finally:
            conn.close()

    def history(self, *, window_days: int = 2) -> list[dict[str, Any]]:
        """取整理历史。API 失败自动降级 sqlite，两者都失败才抛错。"""
        errors: list[str] = []
        if self.url and self.token:
            try:
                records = self._api(window_days)
                if records:
                    return records
                errors.append("API 返回空列表")
                self.notes.append("MoviePilot API 返回空列表，已尝试 sqlite 兜底")
            except Exception as exc:  # noqa: BLE001 - 任何异常都尝试降级
                errors.append(f"API 失败：{exc.__class__.__name__}")
        else:
            errors.append("未配置 API")

        if self.sqlite_path:
            try:
                rows = self._sqlite()
                self.notes.append("MoviePilot 已降级为直读 sqlite（API 不可用）")
                return rows
            except MoviePilotError as exc:
                errors.append(str(exc))

        raise MoviePilotError("；".join(errors) or "无可用数据源")

    def probe(self) -> dict[str, Any]:
        """自检：只取一页，不拉全量。"""
        if self.url and self.token:
            payload = http.get_json(
                f"{self.url}{API_PATH}?page=1&count=1",
                headers=self._headers(), timeout=self.timeout, retries=0,
            )
            batch, total = _extract_list(payload)
            return {"source": "api", "sample": len(batch), "total": total}
        if self.sqlite_path:
            rows = self._sqlite()
            return {"source": "sqlite", "sample": len(rows)}
        raise MoviePilotError("未配置 API 与 sqlite")
