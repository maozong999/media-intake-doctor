"""状态文件：重试提醒预算、上轮快照、运行标记。

全部原子写（os.replace）+ 权限 600，避免断电产生半截 JSON。
时间统一走 clock（UTC+8），不用系统时区，避免容器 TZ 不同导致「今天」错位。
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from . import clock


def _atomic_write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".state_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except OSError:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def load(path: str) -> dict[str, Any]:
    file = Path(path)
    if not file.is_file():
        return {}
    try:
        with open(file, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


class Budget:
    """提醒预算：同一条记录每天最多提醒 1 次，累计 3 次后不再提醒。

    注意这是「提醒」预算，不是「重试」预算。MoviePilot 没有通用的
    单条重试接口，本工具不假装能自动重试，只负责把该人工处理的条目
    收敛成一份待办清单，并限制重复打扰。
    """

    def __init__(self, path: str, *, per_day: int = 1, total: int = 3):
        self.path = path
        self.per_day = per_day
        self.total = total
        self.data = load(path)
        self.today = clock.now().date().isoformat()

    def _entry(self, key: str) -> dict[str, Any]:
        entries = self.data.setdefault("retry", {})
        entry = entries.get(key)
        if not isinstance(entry, dict):
            entry = {"total": 0, "day": "", "day_count": 0}
            entries[key] = entry
        if entry.get("day") != self.today:
            entry["day"] = self.today
            entry["day_count"] = 0
        return entry

    def allowed(self, key: str) -> bool:
        entry = self._entry(key)
        return entry["day_count"] < self.per_day and entry["total"] < self.total

    def consume(self, key: str) -> None:
        entry = self._entry(key)
        entry["day_count"] += 1
        entry["total"] += 1

    def exhausted(self, key: str) -> bool:
        return self._entry(key)["total"] >= self.total

    def prune(self, keep_keys: set[str]) -> None:
        """清掉已经不再出现的记录，避免状态文件无限增长。"""
        entries = self.data.get("retry")
        if not isinstance(entries, dict):
            return
        for key in list(entries):
            if key not in keep_keys:
                entries.pop(key, None)

    def save(self) -> None:
        _atomic_write(Path(self.path), self.data)


class Snapshot:
    """上一轮每条目的状态，用于算「新增异常 / 已恢复 / 持续异常」。

    没有对比就会每天推同样的异常，用户很快会关掉通知。
    """

    def __init__(self, path: str):
        self.path = path
        data = load(path)
        items = data.get("items")
        self.items: dict[str, str] = items if isinstance(items, dict) else {}
        streaks = data.get("streaks")
        self.streaks: dict[str, int] = {
            str(k): int(v) for k, v in (streaks or {}).items()
            if isinstance(v, (int, float))
        } if isinstance(streaks, dict) else {}
        self.stamp = str(data.get("stamp") or "")

    def status_of(self, key: str) -> str | None:
        return self.items.get(key)

    def streak_of(self, key: str) -> int:
        """上轮为止该条目已连续异常多少轮。"""
        return int(self.streaks.get(key, 0))

    def save(self, items: dict[str, str], stamp: str,
             streaks: dict[str, int] | None = None) -> None:
        payload: dict[str, Any] = {"stamp": stamp, "items": items}
        if streaks is not None:
            payload["streaks"] = streaks
        _atomic_write(Path(self.path), payload)


def mark_run(state_dir: str, *, ok: bool, stamp: str) -> None:
    """记录最近一次运行，供容器健康检查判断是否卡死。"""
    _atomic_write(Path(state_dir) / "last_run.json", {
        "stamp": stamp,
        "ok": ok,
        "at": clock.now().strftime("%Y-%m-%d %H:%M:%S"),
        "epoch": int(clock.now().timestamp()),
    })


def last_run(state_dir: str) -> dict[str, Any]:
    return load(str(Path(state_dir) / "last_run.json"))