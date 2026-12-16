"""Emby 数据源：只读查询 + 受控刷新。

分页拉取：大库（几万集）一次 Limit=100000 会被服务端截断或超时，
这里按 StartIndex 循环，直到拿满 TotalRecordCount 或返回空页。
"""
from __future__ import annotations

from typing import Any

from .. import http

PAGE_SIZE = 2000
MAX_PAGES = 200


class EmbyError(Exception):
    pass


class Emby:
    def __init__(self, url: str, token: str, *, timeout: int = 15, retries: int = 2):
        self.url = url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self.retries = retries

    def _headers(self) -> dict[str, str]:
        return {"X-Emby-Token": self.token}

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        query = ""
        if params:
            query = "?" + "&".join(f"{k}={v}" for k, v in params.items() if v is not None)
        return http.get_json(f"{self.url}/emby{path}{query}", headers=self._headers(),
                             timeout=self.timeout, retries=self.retries)

    def _items(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        """分页拉取 /Items，返回全部条目。"""
        collected: list[dict[str, Any]] = []
        start = 0
        for _ in range(MAX_PAGES):
            page_params = dict(params)
            page_params["StartIndex"] = start
            page_params["Limit"] = PAGE_SIZE
            payload = self._get("/Items", page_params) or {}
            if not isinstance(payload, dict):
                break
            batch = payload.get("Items") or []
            if not isinstance(batch, list) or not batch:
                break
            collected.extend(item for item in batch if isinstance(item, dict))
            total = payload.get("TotalRecordCount")
            start += len(batch)
            if isinstance(total, int) and start >= total:
                break
            if len(batch) < PAGE_SIZE:
                break
        return collected

    # ---------- 查询 ----------

    def system_info(self) -> dict[str, Any]:
        return self._get("/System/Info") or {}

    def busy_tasks(self) -> list[str]:
        """返回正在运行的扫描/刷新任务名，用于避免读到中间态。"""
        payload = self._get("/ScheduledTasks") or []
        busy: list[str] = []
        for task in payload if isinstance(payload, list) else []:
            state = str(task.get("State", "")).lower()
            if state in {"running", "cancelling"}:
                name = str(task.get("Name", ""))
                if any(word in name for word in ("扫描", "Scan", "刷新", "Refresh")):
                    busy.append(name)
        return busy

    def series(self) -> list[dict[str, Any]]:
        return self._items({
            "IncludeItemTypes": "Series",
            "Recursive": "true",
            "Fields": "Path,ProviderIds",
        })

    def episodes(self, series_id: str) -> list[dict[str, Any]]:
        return self._items({
            "ParentId": series_id,
            "IncludeItemTypes": "Episode",
            "Recursive": "true",
            "Fields": "Path,ProviderIds,ImageTags,MediaSources,Overview,IndexNumber,"
                      "ParentIndexNumber,DateCreated,PremiereDate",
        })

    def movies(self) -> list[dict[str, Any]]:
        return self._items({
            "IncludeItemTypes": "Movie",
            "Recursive": "true",
            "Fields": "Path,ProviderIds,ImageTags,MediaSources,Overview,DateCreated",
        })

    def item(self, item_id: str) -> dict[str, Any]:
        return self._get(f"/Items/{item_id}") or {}

    # ---------- 写操作 ----------

    def refresh(self, item_id: str, *, recursive: bool = False) -> tuple[int, bool]:
        """刷新元数据。默认不覆盖已有元数据与图片。

        返回 (HTTP 状态码, 是否成功)。旧实现只返回状态码，调用方把 404
        也当成功写进报告，属于假成功，这里显式判定 2xx。
        """
        params = {
            "Recursive": "true" if recursive else "false",
            "MetadataRefreshMode": "Default",
            "ImageRefreshMode": "Default",
            "ReplaceAllMetadata": "false",
            "ReplaceAllImages": "false",
        }
        query = "&".join(f"{k}={v}" for k, v in params.items())
        status, _ = http.request(
            f"{self.url}/emby/Items/{item_id}/Refresh?{query}",
            method="POST", headers=self._headers(), timeout=self.timeout, retries=0,
        )
        return status, 200 <= status < 300

    def probe(self) -> dict[str, Any]:
        info = self.system_info()
        return {
            "server": info.get("ServerName"),
            "version": info.get("Version"),
            "id": info.get("Id"),
        }