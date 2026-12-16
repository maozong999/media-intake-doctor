"""失败记录分类。

MoviePilot 没有通用的单条重试接口，所以这里只做分类，不假装能重试。
分类的意义是：告诉用户哪些值得再试、哪些重试也没用、哪些其实是幂等跳过。

旧实现把 "skip" 当关键字匹配，会把 "skipped due to error" 这类真实失败
误判成跳过；把 "not found" 一律当永久失败，会把 API 404 和源文件缺失混在一起。
这里改成组合判断。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

SKIP_HINTS = ("已存在", "跳过整理", "overwrite", "same file", "目标文件已存在")
PERMANENT_HINTS = ("源文件不存在", "no such file", "permission denied", "权限不足",
                   "路径非法", "invalid path", "disk full", "空间不足", "只读文件系统")
TRANSIENT_HINTS = ("timeout", "timed out", "超时", "connection", "连接", "reset",
                   "temporarily", "502", "503", "504", "429", "rate limit", "网络")


@dataclass
class Failure:
    title: str = ""
    stage: str = ""
    category: str = "unknown"
    errmsg: str = ""
    retry_count: int = 0
    record_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "stage": self.stage,
            "category": self.category,
            "errmsg": self.errmsg,
            "retry_count": self.retry_count,
            "id": self.record_id,
        }


def classify_one(record: dict[str, Any]) -> Failure:
    errmsg = str(record.get("errmsg") or record.get("message") or "").strip()
    lowered = errmsg.lower()
    failure = Failure(
        title=str(record.get("title") or ""),
        stage=str(record.get("stage") or ""),
        errmsg=errmsg,
        retry_count=int(record.get("retry_count") or 0),
        record_id=str(record.get("id") or ""),
    )

    if any(hint in lowered for hint in SKIP_HINTS):
        failure.category = "skip"
    elif any(hint in lowered for hint in PERMANENT_HINTS):
        failure.category = "permanent"
    elif any(hint in lowered for hint in TRANSIENT_HINTS):
        failure.category = "transient"
    else:
        failure.category = "unknown"
    return failure


def classify(records: list[dict[str, Any]]) -> list[Failure]:
    """只处理失败记录，成功记录直接跳过。"""
    failures: list[Failure] = []
    for record in records:
        status = str(record.get("status"))
        if status in {"1", "True", "true"}:
            continue
        failures.append(classify_one(record))
    return failures


def summarize(failures: list[Failure]) -> dict[str, int]:
    """统计时把 skip 单独列出，不计入待处理。"""
    counts = {"skip": 0, "permanent": 0, "transient": 0, "unknown": 0}
    for failure in failures:
        counts[failure.category] = counts.get(failure.category, 0) + 1
    counts["actionable"] = counts["permanent"] + counts["transient"] + counts["unknown"]
    return counts
