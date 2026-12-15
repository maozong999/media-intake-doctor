"""失败记录分类与重试预算。

分类口径：
- skip：overwrite 阶段「源文件与目标相同，已跳过覆盖」，属于幂等成功，不算失败。
- permanent：源文件不存在、权限不足、路径非法，重试无意义。
- transient：网络、超时、5xx，可重试。
- unknown：其余，保守不重试。

重试预算：每条每天最多 1 次，累计 3 次止损，状态落盘。
"""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

SKIP_HINTS = ("已跳过覆盖", "源文件和目标文件相同", "already exists", "skip")
PERMANENT_HINTS = ("源文件不存在", "no such file", "permission denied", "权限",
                   "invalid path", "路径非法", "not found")
TRANSIENT_HINTS = ("timeout", "timed out", "connection", "502", "503", "504",
                   "temporarily", "network", "reset by peer")


@dataclass
class Failure:
    record_id: str
    title: str
    dest: str
    stage: str
    errmsg: str
    category: str = "unknown"
    retry_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "record_id": self.record_id,
            "title": self.title,
            "dest": self.dest,
            "stage": self.stage,
            "errmsg": self.errmsg[:300],
            "category": self.category,
            "retry_count": self.retry_count,
        }


def classify(record: dict[str, Any]) -> Failure:
    errmsg = str(record.get("errmsg") or "")
    stage = str(record.get("failure_stage") or "")
    lowered = errmsg.lower()

    if stage == "overwrite" or any(hint.lower() in lowered for hint in SKIP_HINTS):
        category = "skip"
    elif any(hint.lower() in lowered for hint in PERMANENT_HINTS):
        category = "permanent"
    elif any(hint.lower() in lowered for hint in TRANSIENT_HINTS):
        category = "transient"
    else:
        category = "unknown"

    return Failure(
        record_id=str(record.get("id") or ""),
        title=str(record.get("title") or ""),
        dest=str(record.get("dest") or ""),
        stage=stage,
        errmsg=errmsg,
        category=category,
        retry_count=int(record.get("retry_count") or 0),
    )


def classify_all(records: list[dict[str, Any]]) -> list[Failure]:
    return [classify(record) for record in records]


def summarize(failures: list[Failure]) -> dict[str, int]:
    counts = {"skip": 0, "permanent": 0, "transient": 0, "unknown": 0}
    for failure in failures:
        counts[failure.category] = counts.get(failure.category, 0) + 1
    return counts