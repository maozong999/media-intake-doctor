"""统一时间：默认 UTC+8，可用 INTAKE_TZ_OFFSET 覆盖。

不依赖容器内系统时区，镜像不需要装 tzdata，跨环境行为一致。
返回 naive datetime，便于与文件 mtime 等 naive 值直接比较。
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

DEFAULT_OFFSET_HOURS = 8.0


def _offset_hours() -> float:
    raw = os.environ.get("INTAKE_TZ_OFFSET", "").strip()
    if not raw:
        return DEFAULT_OFFSET_HOURS
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_OFFSET_HOURS
    # 现实时区范围，超出视为配置错误，回退默认值而不是算出离谱时间
    if not -12.0 <= value <= 14.0:
        return DEFAULT_OFFSET_HOURS
    return value


OFFSET = timedelta(hours=_offset_hours())


def offset_label() -> str:
    hours = OFFSET.total_seconds() / 3600
    sign = "+" if hours >= 0 else "-"
    whole = int(abs(hours))
    minutes = int(round((abs(hours) - whole) * 60))
    return f"UTC{sign}{whole:02d}:{minutes:02d}"


def now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None) + OFFSET


def from_timestamp(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, timezone.utc).replace(tzinfo=None) + OFFSET


def to_local(value: datetime) -> datetime:
    """把带时区的时间换算到本工具时区；naive 值原样返回。"""
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None) + OFFSET
