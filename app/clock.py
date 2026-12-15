"""统一时间：固定 UTC+8，不依赖容器内系统时区。

这样镜像不需要装 tzdata，跨环境行为一致。
返回 naive datetime，便于与文件 mtime 等 naive 值直接比较。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

OFFSET = timedelta(hours=8)


def now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None) + OFFSET


def from_timestamp(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, timezone.utc).replace(tzinfo=None) + OFFSET