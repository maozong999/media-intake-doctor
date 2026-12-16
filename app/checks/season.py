"""重复季目录巡检：只报告，绝不删除。

历史脚本 season_dup_guard 会直接清理 115 上的同名空 Season 目录。公开镜像
不做这件事：删除是不可逆的，且 115 目录操作会显著增加风控风险。这里只做
本地只读扫描，把「同一部剧下出现多个指向同一季的目录」列出来，由用户自己
决定怎么处理。

识别范围：
- Season 1 / Season 01 / season1 / S01 / S1
- 第1季 / 第一季（仅阿拉伯数字，中文数字不猜）
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

_SEASON_PATTERNS = (
    re.compile(r"^(?:season|s)[\s._-]*0*(\d{1,2})$", re.IGNORECASE),
    re.compile(r"^第\s*0*(\d{1,2})\s*季$"),
)
_SKIP_DIRS = {"@eadir", "#recycle", "$recycle.bin", "system volume information"}


def season_number(name: str) -> int | None:
    text = (name or "").strip()
    for pattern in _SEASON_PATTERNS:
        match = pattern.match(text)
        if match:
            return int(match.group(1))
    return None


def _scan_show(show_dir: Path, max_entries: int) -> list[dict[str, Any]]:
    try:
        entries = [entry for entry in os.scandir(show_dir) if entry.is_dir()]
    except OSError:
        return []
    if len(entries) > max_entries:
        return []

    grouped: dict[int, list[str]] = {}
    for entry in entries:
        if entry.name.lower() in _SKIP_DIRS:
            continue
        number = season_number(entry.name)
        if number is None:
            continue
        grouped.setdefault(number, []).append(entry.name)

    duplicates = []
    for number, names in sorted(grouped.items()):
        if len(names) < 2:
            continue
        duplicates.append({
            "show": show_dir.name,
            "show_dir": str(show_dir),
            "season": number,
            "dirs": sorted(names),
        })
    return duplicates


def check(cfg, *, max_entries: int = 200) -> dict[str, Any]:
    """扫描所有媒体库根目录下的一层剧目录。"""
    duplicates: list[dict[str, Any]] = []
    scanned = 0
    errors: list[str] = []

    for root in cfg.roots():
        base = Path(root)
        if not base.is_dir():
            errors.append(f"媒体库根目录不存在：{root}")
            continue
        try:
            shows = [entry for entry in os.scandir(base) if entry.is_dir()]
        except OSError as exc:
            errors.append(f"目录读取失败 {root}：{exc.__class__.__name__}")
            continue
        for show in shows:
            if show.name.lower() in _SKIP_DIRS:
                continue
            scanned += 1
            duplicates.extend(_scan_show(Path(show.path), max_entries))

    return {
        "scanned_shows": scanned,
        "duplicates": duplicates,
        "duplicate_count": len(duplicates),
        "errors": errors,
    }


def render(payload: dict[str, Any]) -> str:
    lines = [f"# 重复季目录巡检 {payload.get('stamp', '')}", ""]
    lines.append(f"- 扫描剧目录 {payload.get('scanned_shows', 0)} 个")
    lines.append(f"- 重复季目录 {payload.get('duplicate_count', 0)} 组")
    lines.append("- 本任务只读，不会删除或移动任何目录")
    lines.append("")

    errors = payload.get("errors") or []
    if errors:
        lines.append("## 本轮错误")
        lines.append("")
        for error in errors:
            lines.append(f"- {error}")
        lines.append("")

    duplicates = payload.get("duplicates") or []
    if duplicates:
        lines.append("## 明细")
        lines.append("")
        lines.append("| 剧名 | 季 | 目录 |")
        lines.append("| --- | --- | --- |")
        for entry in duplicates[:100]:
            lines.append(
                f"| {entry.get('show')} | S{int(entry.get('season', 0)):02d} "
                f"| {', '.join(entry.get('dirs') or [])} |"
            )
        if len(duplicates) > 100:
            lines.append(f"| … | | 其余 {len(duplicates) - 100} 组见 JSON |")
        lines.append("")
    else:
        lines.append("本轮未发现重复季目录。")
        lines.append("")
    return "\n".join(lines)