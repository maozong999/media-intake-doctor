"""与上一轮结果对比：新增异常 / 已恢复 / 持续异常。

没有对比就会每天推同样的异常，用户很快会关掉通知。
「持续异常」只在报告里列，不进推送正文。
"""
from __future__ import annotations

from typing import Any

from .state import Snapshot

ABNORMAL = {
    "missing_strm", "missing_emby", "missing_file",
    "dir_missing", "local_unreadable", "no_episode_parsed",
}
NEUTRAL = {"ok", "emby_skipped"}


def compare(items: list[Any], snapshot: Snapshot) -> dict[str, Any]:
    new: list[dict[str, Any]] = []
    recovered: list[dict[str, Any]] = []
    persistent: list[dict[str, Any]] = []

    current_keys: set[str] = set()
    for item in items:
        current_keys.add(item.key)
        prev = snapshot.status_of(item.key)
        entry = {
            "key": item.key,
            "title": item.title or item.key,
            "media_type": item.media_type,
            "status": item.status,
            "prev": prev or "",
            "detail": item.detail,
        }
        if item.status in ABNORMAL:
            if prev in ABNORMAL:
                persistent.append(entry)
            else:
                new.append(entry)
        elif item.status == "ok" and prev in ABNORMAL:
            recovered.append(entry)

    vanished = [
        {"key": key, "prev": status}
        for key, status in snapshot.items.items()
        if key not in current_keys and status in ABNORMAL
    ]

    return {
        "has_baseline": bool(snapshot.items),
        "baseline_stamp": snapshot.stamp,
        "new": new,
        "recovered": recovered,
        "persistent": persistent,
        "vanished": vanished,
        "new_count": len(new),
        "recovered_count": len(recovered),
        "persistent_count": len(persistent),
        "vanished_count": len(vanished),
    }


def snapshot_items(items: list[Any]) -> dict[str, str]:
    return {item.key: item.status for item in items}