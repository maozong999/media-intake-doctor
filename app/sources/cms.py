"""cloud-media-sync（CMS）只读核对。

CMS 的 cloud_data 表记录「已同步到网盘的文件」，path 是本地 strm 路径。
它比 MoviePilot 更接近真实落盘状态，能发现两类 MP 侧看不到的缺口：

1. CMS 有记录，本地文件却没了（被误删、挂载掉线）→ cms_orphan
2. 本地有文件，CMS 没有记录（同步中断）→ 只做统计，不逐条报

表结构随 CMS 版本变化，全部动态探测：找不到表或列就跳过并说明原因，
绝不猜列名、绝不写库。默认关闭，开启后也只读。
"""
from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

from .. import clock

PATH_COLUMNS = ("path", "file_path", "local_path", "strm_path", "dest")
TIME_COLUMNS = ("updated_at", "created_at", "mtime", "date", "update_time", "create_time")
TABLE_CANDIDATES = ("cloud_data", "cloud_data_history", "file_data")


class CmsError(Exception):
    pass


@dataclass
class CmsOrphan:
    path: str
    pick_code: str = ""
    updated: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"path": self.path, "pick_code": self.pick_code, "updated": self.updated}


class Cms:
    def __init__(self, sqlite_path: str, *, table: str = "", window_days: int = 7):
        self.sqlite_path = sqlite_path
        self.table = table
        self.window_days = window_days
        self._resolved: tuple[str, str, str] | None = None
        # 探测过程中的降级说明（表缺失、列缺失等），由调用方并入报告
        self.notes: list[str] = []

    # ---------- 探测 ----------

    def _connect(self) -> sqlite3.Connection:
        path = Path(self.sqlite_path)
        if not path.is_file():
            raise CmsError(f"CMS 数据库不存在：{self.sqlite_path}")
        try:
            conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
        except sqlite3.Error as exc:
            raise CmsError(f"打开 CMS 数据库失败：{exc}") from exc
        conn.row_factory = sqlite3.Row
        return conn

    def resolve(self) -> tuple[str, str, str]:
        """返回 (表名, 路径列, 时间列)。时间列可能为空字符串。"""
        if self._resolved:
            return self._resolved
        conn = self._connect()
        try:
            tables = [row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")]
            candidates = [self.table] if self.table else list(TABLE_CANDIDATES)
            candidates += [t for t in tables if t not in candidates]

            for table in candidates:
                if table not in tables:
                    continue
                columns = [row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')]
                lowered = {c.lower(): c for c in columns}
                path_col = next((lowered[c] for c in PATH_COLUMNS if c in lowered), "")
                if not path_col:
                    continue
                time_col = next((lowered[c] for c in TIME_COLUMNS if c in lowered), "")
                self._resolved = (table, path_col, time_col)
                return self._resolved
        finally:
            conn.close()
        raise CmsError("CMS 数据库里找不到含路径列的表，可能版本不兼容")

    # ---------- 查询 ----------

    def recent(self) -> list[dict[str, Any]]:
        table, path_col, time_col = self.resolve()
        conn = self._connect()
        try:
            columns = [row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')]
            lowered = {c.lower(): c for c in columns}
            pick_col = lowered.get("pick_code") or lowered.get("pickcode") or ""
            select = [f'"{path_col}" AS path']
            select.append(f'"{pick_col}" AS pick_code' if pick_col else "'' AS pick_code")
            select.append(f'"{time_col}" AS updated' if time_col else "'' AS updated")

            sql = f'SELECT {", ".join(select)} FROM "{table}"'
            args: tuple[Any, ...] = ()
            if time_col:
                since = (clock.now() - timedelta(days=self.window_days)).strftime("%Y-%m-%d %H:%M:%S")
                sql += f' WHERE "{time_col}" >= ?'
                args = (since,)
            sql += " ORDER BY 1 DESC LIMIT 20000"
            return [dict(row) for row in conn.execute(sql, args)]
        except sqlite3.Error as exc:
            raise CmsError(f"读取 CMS 记录失败：{exc}") from exc
        finally:
            conn.close()

    def probe(self) -> dict[str, Any]:
        table, path_col, time_col = self.resolve()
        rows = self.recent()
        return {"table": table, "path_column": path_col,
                "time_column": time_col or "(无)", "rows": len(rows)}


def check(items: list[Any], cms: Cms, *, library_root: str | Iterable[str]) -> dict[str, Any]:
    """核对 CMS 记录与本地文件。

    - 给每个体检项打 cms_seen 标记（按 dest 目录前缀匹配）
    - 汇总「CMS 有记录但本地文件不存在」的孤儿记录

    library_root 支持多个根目录：只传第一个根会让第二个库的记录
    全部被当成「不在范围内」而静默丢弃。
    """
    roots = [library_root] if isinstance(library_root, str) else list(library_root)
    roots = [root.rstrip("/") for root in roots if root]
    rows = cms.recent()
    paths: list[str] = []
    for row in rows:
        path = str(row.get("path") or "").strip()
        if path and any(path == root or path.startswith(root + os.sep) for root in roots):
            paths.append(path)

    for item in items:
        prefix = item.dest_dir.rstrip("/") + os.sep
        item.cms_seen = any(p == item.dest_file or p.startswith(prefix) for p in paths)

    orphans: list[CmsOrphan] = []
    for row in rows:
        path = str(row.get("path") or "").strip()
        if not path:
            continue
        if not any(path == root or path.startswith(root + os.sep) for root in roots):
            continue
        if not Path(path).exists():
            orphans.append(CmsOrphan(
                path=path,
                pick_code=str(row.get("pick_code") or ""),
                updated=str(row.get("updated") or ""),
            ))

    return {
        "records": len(paths),
        "orphans": len(orphans),
        "orphan_list": [o.to_dict() for o in orphans[:100]],
        "untracked": sum(1 for item in items if item.cms_seen is False),
    }