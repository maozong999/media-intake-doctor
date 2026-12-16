"""待办清单：把「需要人工处理」的条目收敛成一份可执行 Markdown。

MoviePilot 没有通用的单条重试接口，本工具不假装能自动重试。
能做的是：把网络类失败、源缺失、Emby 未收录等分门别类列清楚，
并给出下一步该点哪里，避免用户对着 JSON 报告自己找。
"""
from __future__ import annotations

from typing import Any

from . import clock
from .checks.retry import Failure

CATEGORY_HINT = {
    "transient": "网络/超时类，可在 MoviePilot 历史记录里手动重试",
    "permanent": "源文件缺失或权限问题，重试无效，需检查源目录与挂载",
    "unknown": "未识别错误，建议先看 MoviePilot 日志再决定",
}

STATUS_HINT = {
    "missing_strm": "本地缺 strm：检查 cloud-media-sync 是否同步完成，或手动补建",
    "missing_emby": "Emby 缺集：先确认文件存在，再在 Emby 里对该剧执行「刷新元数据」",
    "missing_file": "目录内无视频文件：确认整理是否真的落盘",
    "dir_missing": "目标目录不存在：检查媒体库挂载与 MoviePilot 目标路径",
    "local_unreadable": "目录不可读：检查容器内 UID 10001 的读权限",
    "no_episode_parsed": "无法解析季集号：文件名不规范，需人工确认",
}


def build(report: dict[str, Any], *, max_items: int = 50) -> str:
    lines: list[str] = []
    lines.append(f"# 待办清单 {clock.now().strftime('%Y-%m-%d %H:%M')}")
    lines.append("")
    lines.append("> 本清单由 media-intake-doctor 生成，只做归类，不自动执行任何写操作。")
    lines.append("")

    items = [item for item in report.get("items", []) if item.get("status") != "ok"]
    failures = report.get("failures", [])
    meta = report.get("metadata", {})

    section = 0

    actionable = [f for f in failures if f.get("category") in {"transient", "permanent", "unknown"}]
    if actionable:
        section += 1
        lines.append(f"## {section}. 整理失败记录（{len(actionable)} 条）")
        lines.append("")
        lines.append("| 标题 | 阶段 | 分类 | 错误 | 建议 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for failure in actionable[:max_items]:
            category = failure.get("category", "unknown")
            errmsg = str(failure.get("errmsg") or "").replace("|", "/")[:80]
            lines.append(
                f"| {failure.get('title') or '-'} | {failure.get('stage') or '-'} | "
                f"{category} | {errmsg or '-'} | {CATEGORY_HINT.get(category, '-')} |"
            )
        if len(actionable) > max_items:
            lines.append(f"| … | | | 其余 {len(actionable) - max_items} 条见 JSON | |")
        lines.append("")

    if items:
        section += 1
        lines.append(f"## {section}. 入库异常（{len(items)} 条）")
        lines.append("")
        lines.append("| 标题 | 类型 | 状态 | 缺集 | 建议 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for item in items[:max_items]:
            missing = item.get("missing_local") or item.get("missing_emby") or []
            missing_text = ", ".join(missing[:8]) + ("…" if len(missing) > 8 else "")
            lines.append(
                f"| {item.get('title') or item.get('key')} | "
                f"{'电影' if item.get('media_type') == 'movie' else '剧集'} | "
                f"{item.get('status')} | {missing_text or '-'} | "
                f"{STATUS_HINT.get(item.get('status'), '-')} |"
            )
        if len(items) > max_items:
            lines.append(f"| … | | | 其余 {len(items) - max_items} 条见 JSON | |")
        lines.append("")

    refreshable = meta.get("refreshable", [])
    if refreshable:
        section += 1
        lines.append(f"## {section}. 元数据可刷新（{len(refreshable)} 条）")
        lines.append("")
        lines.append("nfo 里有内容但 Emby 没读到，开启 `--apply` 后本工具会自动刷新；也可手动在 Emby 里刷新。")
        lines.append("")
        for entry in refreshable[:max_items]:
            lines.append(f"- {entry.get('name') or '-'}：{', '.join(entry.get('problems', []))}")
        lines.append("")

    orphans = report.get("cms", {}).get("orphan_list", [])
    if orphans:
        section += 1
        lines.append(f"## {section}. CMS 有记录但本地文件不存在（{len(orphans)} 条）")
        lines.append("")
        lines.append("可能是文件被误删或挂载掉线，建议先确认挂载再决定是否重新同步。")
        lines.append("")
        for orphan in orphans[:max_items]:
            lines.append(f"- `{orphan.get('path')}`")
        lines.append("")

    if section == 0:
        lines.append("本轮无需人工处理。")
        lines.append("")

    return "\n".join(lines)


def failures_for_todo(failures: list[Failure]) -> list[dict[str, Any]]:
    return [f.to_dict() for f in failures if f.category != "skip"]