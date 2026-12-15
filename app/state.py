"""状态文件：重试预算与任务锁，原子写，权限 600。"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import date
from pathlib import Path
from typing import Any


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
    """每条记录的重试预算：每天 1 次，累计 3 次止损。"""

    def __init__(self, path: str, *, per_day: int = 1, total: int = 3):
        self.path = path
        self.per_day = per_day
        self.total = total
        self.data = load(path)
        self.today = date.today().isoformat()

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

    def save(self) -> None:
        _atomic_write(Path(self.path), self.data)