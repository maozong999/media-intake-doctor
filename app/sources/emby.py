"""Emby 数据源：只读查询 + 受控刷新。"""
from __future__ import annotations

from typing import Any

from .. import http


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
        payload = self._get("/Items", {
            "IncludeItemTypes": "Series",
            "Recursive": "true",
            "Fields": "Path,ProviderIds",
            "Limit": 100000,
        }) or {}
        return payload.get("Items", []) if isinstance(payload, dict) else []

    def episodes(self, series_id: str) -> list[dict[str, Any]]:
        payload = self._get("/Items", {
            "ParentId": series_id,
            "IncludeItemTypes": "Episode",
            "Recursive": "true",
            "Fields": "Path,ProviderIds,ImageTags,MediaSources,Overview,IndexNumber,"
                      "ParentIndexNumber,DateCreated,PremiereDate",
            "Limit": 100000,
        }) or {}
        return payload.get("Items", []) if isinstance(payload, dict) else []

    def movies(self) -> list[dict[str, Any]]:
        payload = self._get("/Items", {
            "IncludeItemTypes": "Movie",
            "Recursive": "true",
            "Fields": "Path,ProviderIds,ImageTags,MediaSources,Overview,DateCreated",
            "Limit": 100000,
        }) or {}
        return payload.get("Items", []) if isinstance(payload, dict) else []

    def item(self, item_id: str) -> dict[str, Any]:
        return self._get(f"/Items/{item_id}") or {}

    # ---------- 写操作 ----------

    def refresh(self, item_id: str, *, recursive: bool = False) -> int:
        """刷新元数据。默认不覆盖已有元数据与图片。"""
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
        return status

    def probe(self) -> dict[str, Any]:
        info = self.system_info()
        return {
            "server": info.get("ServerName"),
            "version": info.get("Version"),
            "id": info.get("Id"),
        }