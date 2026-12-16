"""cron 表达式解析：只支持语义明确、可预测的子集。

支持三种：
- "M H * * *"     每天固定时刻
- "*/N * * * *"   每 N 分钟
- "M */H * * *"   每 H 小时的第 M 分

其余形式（含星期、日期、月份限定）一律拒绝。宁可启动时报错，
也不要「看起来支持、实际语义错」——例如 "*/30 8 * * *" 若被当成
每 30 分钟全天跑，就会在用户不知情时反复打 Emby。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from . import clock


class CronError(ValueError):
    """cron 表达式非法。"""


@dataclass(frozen=True)
class Schedule:
    kind: str          # daily / every_minutes / every_hours
    minute: int = 0
    hour: int = 0
    step: int = 0

    def describe(self) -> str:
        if self.kind == "daily":
            return f"每天 {self.hour:02d}:{self.minute:02d}"
        if self.kind == "every_minutes":
            return f"每 {self.step} 分钟"
        return f"每 {self.step} 小时的第 {self.minute} 分"

    def interval_seconds(self) -> int:
        """名义间隔，用于健康检查判断「多久没跑算异常」。"""
        if self.kind == "daily":
            return 86400
        if self.kind == "every_minutes":
            return max(60, self.step * 60)
        return max(3600, self.step * 3600)

    def next_run(self, now: datetime | None = None) -> datetime:
        return next_run(self, now)


def _int(text: str, label: str) -> int:
    try:
        return int(text)
    except (TypeError, ValueError):
        raise CronError(f"{label}不是整数：{text!r}") from None


def parse(expr: str) -> Schedule:
    parts = str(expr).split()
    if len(parts) != 5:
        raise CronError(f"cron 需 5 段：{expr!r}")
    minute, hour, dom, month, dow = parts
    if dom != "*" or month != "*" or dow != "*":
        raise CronError("仅支持每天/每小时的固定节奏，日/月/周字段必须为 *")

    if minute.startswith("*/"):
        if hour != "*":
            raise CronError("分钟步长模式不支持限定小时，请改用 'M */H * * *'")
        step = _int(minute[2:], "分钟步长")
        if not 1 <= step <= 59:
            raise CronError("分钟步长需在 1-59")
        return Schedule("every_minutes", step=step)

    m = _int(minute, "分钟")
    if not 0 <= m <= 59:
        raise CronError("分钟需在 0-59")

    if hour.startswith("*/"):
        step = _int(hour[2:], "小时步长")
        if not 1 <= step <= 23:
            raise CronError("小时步长需在 1-23")
        return Schedule("every_hours", minute=m, step=step)

    h = _int(hour, "小时")
    if not 0 <= h <= 23:
        raise CronError("小时需在 0-23")
    return Schedule("daily", minute=m, hour=h)


def next_run(schedule: Schedule, now: datetime | None = None) -> datetime:
    now = (now or clock.now()).replace(second=0, microsecond=0)

    if schedule.kind == "every_minutes":
        step = schedule.step
        add = step - (now.minute % step)
        return now + timedelta(minutes=add)

    if schedule.kind == "every_hours":
        step = schedule.step
        candidate = now.replace(minute=schedule.minute)
        if candidate <= now:
            candidate += timedelta(hours=1)
        for _ in range(24):
            if candidate.hour % step == 0:
                return candidate
            candidate += timedelta(hours=1)
        return candidate

    target = now.replace(hour=schedule.hour, minute=schedule.minute)
    if target <= now:
        target += timedelta(days=1)
    return target