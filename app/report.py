"""报告生成：JSON（机器读）+ Markdown（人读），并清理过期报告。"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import clock


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".report_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.replace(tmp, path)
        # 报告不含凭据，但也不该是 777；固定 644 便于宿主查看
        os.chmod(path, 0o644)
    except OSError:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _fmt_eps(eps: list[str], limit: int = 12) -> str:
    if not eps:
        return "-"
    if len(eps) <= limit:
        return ", ".join(eps)
    return ", ".join(eps[:limit]) + f" …(+{len(eps) - limit})"


def render_markdown(report: dict[str, Any]) -> str:
    meta = report.get("meta", {})
    intake = report.get("intake", {})
    meta_check = report.get("metadata", {})
    retry = report.get("retry", {})
    actions = report.get("actions", [])

    lines: list[str] = []
    lines.append(f"# 媒体入库体检报告 {meta.get('date', '')}")
    lines.append("")
    mode = "DRY-RUN（只读）" if meta.get("dry_run") else "APPLY（允许写操作）"
    lines.append(f"- 运行模式：{mode}")
    lines.append(f"- 核对窗口：近 {meta.get('window_days')} 天")
    lines.append(f"- 耗时：{meta.get('elapsed_seconds', 0):.1f}s")
    lines.append("")

    lines.append("## 一、入库核对")
    lines.append("")
    lines.append("| 指标 | 数量 |")
    lines.append("| --- | --- |")
    for label, key in (
        ("待核对条目", "total"),
        ("正常", "ok"),
        ("本地缺 strm", "missing_strm"),
        ("Emby 缺集", "missing_emby"),
        ("目录不存在", "dir_missing"),
        ("目录不可读", "local_unreadable"),
        ("无法解析集号", "no_episode_parsed"),
    ):
        lines.append(f"| {label} | {intake.get(key, 0)} |")
    lines.append("")

    abnormal = [item for item in report.get("items", []) if item.get("status") != "ok"]
    if abnormal:
        lines.append("### 异常明细")
        lines.append("")
        lines.append("| 标题 | 状态 | 缺本地 | 缺 Emby | 说明 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for item in abnormal[:50]:
            lines.append(
                f"| {item.get('title') or '-'} | {item.get('status')} | "
                f"{_fmt_eps(item.get('missing_local', []))} | "
                f"{_fmt_eps(item.get('missing_emby', []))} | {item.get('detail') or '-'} |"
            )
        if len(abnormal) > 50:
            lines.append(f"| … | 其余 {len(abnormal) - 50} 条见 JSON | | | |")
        lines.append("")

    lines.append("## 二、元数据新鲜度")
    lines.append("")
    lines.append(f"- 近 {meta.get('metadata_window_days')} 天入库条目中存在问题：{meta_check.get('total', 0)}")
    lines.append(f"- nfo 有内容但 Emby 未生效（可刷新）：{meta_check.get('nfo_ready', 0)}")
    lines.append(f"- 源数据缺失（刷新无效，仅报告）：{meta_check.get('source_missing', 0)}")
    lines.append("")

    for title, key in (("可刷新条目", "refreshable"), ("源数据缺失（需人工）", "unfixable")):
        entries = meta_check.get(key, [])
        if not entries:
            continue
        lines.append(f"### {title}")
        lines.append("")
        lines.append("| 名称 | 问题 |")
        lines.append("| --- | --- |")
        for entry in entries[:30]:
            problems = ", ".join(entry.get("problems", []))
            lines.append(f"| {entry.get('name') or '-'} | {problems} |")
        lines.append("")

    lines.append("## 三、失败记录")
    lines.append("")
    lines.append(f"- 幂等跳过（不计失败）：{retry.get('skip', 0)}")
    lines.append(f"- 可重试（网络类）：{retry.get('transient', 0)}")
    lines.append(f"- 不可重试（源缺失/权限）：{retry.get('permanent', 0)}")
    lines.append(f"- 未分类：{retry.get('unknown', 0)}")
    lines.append("")

    lines.append("## 四、本次动作")
    lines.append("")
    if actions:
        for action in actions:
            lines.append(f"- {action}")
    else:
        lines.append("- 无（只读模式或无需处理）")
    lines.append("")

    return "\n".join(lines)


def write(report: dict[str, Any], report_dir: str, *, keep_days: int = 30) -> dict[str, str]:
    base = Path(report_dir)
    stamp = report.get("meta", {}).get("stamp") or clock.now().strftime("%Y%m%d-%H%M%S")
    payload = json.dumps(report, ensure_ascii=False, indent=2)
    markdown = render_markdown(report)

    json_path = base / f"intake-{stamp}.json"
    md_path = base / f"intake-{stamp}.md"
    _atomic_write(json_path, payload)
    _atomic_write(md_path, markdown)

    latest_json = base / "latest.json"
    latest_md = base / "latest.md"
    _atomic_write(latest_json, payload)
    _atomic_write(latest_md, markdown)

    _cleanup(base, keep_days)
    return {
        "json": str(json_path),
        "markdown": str(md_path),
        "latest_json": str(latest_json),
        "latest_md": str(latest_md),
    }


def _cleanup(base: Path, keep_days: int) -> None:
    if keep_days <= 0:
        return
    cutoff = clock.now() - timedelta(days=keep_days)
    try:
        for entry in base.glob("intake-*.*"):
            try:
                if clock.from_timestamp(entry.stat().st_mtime) < cutoff:
                    entry.unlink()
            except OSError:
                continue
    except OSError:
        return