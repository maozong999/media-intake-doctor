"""统一日志：stdout + 文件，凭据自动脱敏。"""
from __future__ import annotations

import logging
import re
import sys
from pathlib import Path

_SENSITIVE_PATTERNS = [
    # Bearer 先处理，避免被下面的 key=value 规则截断成 "Authorization=*** Bearer xxx"
    (re.compile(r"(Bearer\s+)([A-Za-z0-9\-_\.]{8,})", re.I), r"\1***"),
    # 值里排除括号，避免把 "token=(空)" 这类占位符连同右括号一起吞掉
    (re.compile(r"(X-Emby-Token|Authorization|api_key|apikey|token|key)=(?!Bearer\b)([^&\s\"'()]+)", re.I), r"\1=***"),
    (re.compile(r"(SCT[0-9A-Za-z]{6})[0-9A-Za-z]+"), r"\1***"),
]


class _MaskFilter(logging.Filter):
    """兜底脱敏：即使调用方误把凭据拼进日志，也不会原样落盘。"""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            return True
        for pattern, repl in _SENSITIVE_PATTERNS:
            message = pattern.sub(repl, message)
        record.msg = message
        record.args = ()
        return True


def setup(log_dir: str, level: int = logging.INFO) -> logging.Logger:
    logger = logging.getLogger("intake")
    logger.setLevel(level)
    logger.handlers.clear()

    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S")

    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(fmt)
    stream.addFilter(_MaskFilter())
    logger.addHandler(stream)

    try:
        path = Path(log_dir)
        path.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(path / "intake.log", encoding="utf-8")
        file_handler.setFormatter(fmt)
        file_handler.addFilter(_MaskFilter())
        logger.addHandler(file_handler)
    except OSError as exc:
        logger.warning("日志文件不可写，仅输出到 stdout：%s", exc)

    logger.propagate = False
    return logger