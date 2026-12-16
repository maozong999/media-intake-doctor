"""跨模块共用的小工具。

集中处理三件容易各写各的、最后不一致的事：
1. MoviePilot 的 status 真值判断（1 / "1" / True / "true" / "success"）。
2. 配置里的整数解析：非法值必须报错，不能静默回退默认值。
3. Markdown 表格与列表字段转义：`|` 和换行会直接破坏报告结构。
"""
from __future__ import annotations

from typing import Any

_TRUE_TEXT = {"1", "true", "yes", "on", "success", "ok", "done", "finished"}
_FALSE_TEXT = {"0", "false", "no", "off", "fail", "failed", "error", ""}


def is_success(value: Any) -> bool:
    """MoviePilot 记录是否成功。

    兼容 int 1、字符串 "1"/"true"/"success"、bool True。
    未知值一律按失败处理：宁可多报一条，也不要把失败当成功漏掉。
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value == 1
    text = str(value).strip().lower()
    if text in _TRUE_TEXT:
        return True
    if text in _FALSE_TEXT:
        return False
    return False


def as_int(value: Any, default: int, *, field: str = "") -> int:
    """严格整数解析：非法值抛 ValueError，由调用方转成配置错误。"""
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise ValueError(f"{field or '值'} 不能是布尔值")
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        raise ValueError(f"{field or '值'} 必须是整数，当前为 {value!r}") from None


def md_cell(value: Any) -> str:
    """表格单元格：转义竖线、压掉换行与多余空白。"""
    text = "" if value is None else str(value)
    text = text.replace("\r", " ").replace("\n", " ").replace("|", "\\|")
    return " ".join(text.split())


def md_line(value: Any) -> str:
    """列表项/正文行：只压换行，保留竖线原样。"""
    text = "" if value is None else str(value)
    return " ".join(text.replace("\r", " ").replace("\n", " ").split())


def md_code(value: Any) -> str:
    """代码块内容：去掉可能提前闭合围栏的反引号序列。"""
    text = "" if value is None else str(value)
    return text.replace("```", "'''")