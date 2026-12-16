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
    """对比上轮。persistent 条目带 streak（连续异常轮次），用于升级提醒。"""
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
                entry["streak"] = snapshot.streak_of(item.key) + 1
                persistent.append(entry)
            else:
                entry["streak"] = 1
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
        "long_persistent": [e for e in persistent if e.get("streak", 0) >= 3],
        "long_persistent_count": len([e for e in persistent if e.get("streak", 0) >= 3]),
        "vanished_count": len(vanished),
    }


def snapshot_items(items: list[Any]) -> dict[str, str]:
    return {item.key: item.status for item in items}


def snapshot_streaks(items: list[Any], snapshot: Snapshot) -> dict[str, int]:
    """把本轮连续异常轮次落盘，供下一轮累加。"""
    streaks: dict[str, int] = {}
    for item in items:
        if item.status in ABNORMAL:
            streaks[item.key] = snapshot.streak_of(item.key) + 1
    return streaks
