"""报告输出：JSON（全量）+ Markdown（人看）+ 待办清单。

- 原子写，权限 644（容器内非 root 也能读，宿主机能直接看）。
- latest.json / latest.md 始终指向最近一轮，方便外部脚本取。
- 按天清理，只删自己生成的文件，不碰目录里其他东西。
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from . import clock

VERSION = "0.3.1"
PREFIXES = ("report-", "todo-")


def _atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".report_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except OSError:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _cleanup(directory: Path, keep_days: int) -> None:
    if keep_days <= 0:
        return
    cutoff = clock.now().timestamp() - keep_days * 86400
    for entry in directory.iterdir():
        if not entry.is_file() or not entry.name.startswith(PREFIXES):
            continue
        try:
            if entry.stat().st_mtime < cutoff:
                entry.unlink()
        except OSError:
            continue


def write(report_dir: str, payload: dict[str, Any], *, keep_days: int = 30) -> dict[str, str]:
    directory = Path(report_dir)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = str(payload.get("stamp") or clock.now().strftime("%Y-%m-%d %H:%M:%S"))
    slug = stamp.replace(":", "").replace(" ", "-")

    json_text = json.dumps(payload, ensure_ascii=False, indent=2)
    md_text = render_markdown(payload)

    json_path = directory / f"report-{slug}.json"
    md_path = directory / f"report-{slug}.md"
    _atomic(json_path, json_text)
    _atomic(md_path, md_text)
    _atomic(directory / "latest.json", json_text)
    _atomic(directory / "latest.md", md_text)
    _cleanup(directory, keep_days)

    return {
        "json": str(json_path),
        "markdown": str(md_path),
        "latest_json": str(directory / "latest.json"),
        "latest_md": str(directory / "latest.md"),
    }


def write_kind(report_dir: str, kind: str, payload: dict[str, Any], md_text: str,
               *, keep_days: int = 30) -> dict[str, str]:
    """写「非体检」任务的报告：report-<kind>-<时间>.md/json + latest-<kind>.*。

    体检报告仍走 write()，保持 latest.md 语义不变；其他任务各自有 latest，
    网页上按任务名取最新一份即可，互不覆盖。
    """
    directory = Path(report_dir)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = str(payload.get("stamp") or clock.now().strftime("%Y-%m-%d %H:%M:%S"))
    slug = stamp.replace(":", "").replace(" ", "-")

    json_text = json.dumps(payload, ensure_ascii=False, indent=2)
    json_path = directory / f"report-{kind}-{slug}.json"
    md_path = directory / f"report-{kind}-{slug}.md"
    _atomic(json_path, json_text)
    _atomic(md_path, md_text)
    _atomic(directory / f"latest-{kind}.json", json_text)
    _atomic(directory / f"latest-{kind}.md", md_text)
    _cleanup(directory, keep_days)

    return {
        "json": str(json_path),
        "markdown": str(md_path),
        "latest_json": str(directory / f"latest-{kind}.json"),
        "latest_md": str(directory / f"latest-{kind}.md"),
    }


def write_todo(report_dir: str, text: str) -> str:
    directory = Path(report_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "todo-latest.md"
    _atomic(path, text)
    return str(path)


def render_markdown(payload: dict[str, Any]) -> str:
    summary = payload.get("summary", {}) or {}
    changes = payload.get("changes", {}) or {}
    meta = payload.get("metadata", {}) or {}
    cms = payload.get("cms", {}) or {}
    errors = payload.get("errors", []) or []
    mode = "演练（未写入）" if payload.get("dry_run") else "执行（已写入）"

    lines: list[str] = []
    lines.append(f"# 媒体入库体检报告 {payload.get('stamp', '')}")
    lines.append("")
    lines.append(f"- 版本：{payload.get('version', VERSION)}　模式：{mode}"
                 f"　耗时：{payload.get('duration_seconds', 0)}s")
    lines.append(f"- 条目：{summary.get('total', 0)}（剧集 {summary.get('tv', 0)} / 电影 {summary.get('movie', 0)}）")
    lines.append(f"- 正常：{summary.get('ok', 0)}　本地缺 strm：{summary.get('missing_strm', 0)}"
                 f"　Emby 缺集：{summary.get('missing_emby', 0)}")
    lines.append(f"- 目录缺失：{summary.get('dir_missing', 0)}　目录不可读：{summary.get('local_unreadable', 0)}"
                 f"　无法解析季集：{summary.get('no_episode_parsed', 0)}"
                 f"　Emby 未比对：{summary.get('emby_skipped', 0)}")
    if cms.get("enabled"):
        lines.append(f"- CMS：记录 {cms.get('records', 0)} 条，孤儿 {cms.get('orphans', 0)} 条，"
                     f"未登记 {cms.get('untracked', 0)} 条")
    lines.append("")

    if errors:
        lines.append("## 本轮错误")
        lines.append("")
        for error in errors:
            lines.append(f"- {error}")
        lines.append("")

    if changes.get("has_baseline"):
        lines.append("## 与上轮对比")
        lines.append("")
        lines.append(f"- 新增异常：{changes.get('new_count', 0)}　"
                     f"已恢复：{changes.get('recovered_count', 0)}　"
                     f"持续异常：{changes.get('persistent_count', 0)}　"
                     f"本轮未出现：{changes.get('vanished_count', 0)}")
        lines.append("")
        for entry in changes.get("new", [])[:20]:
            lines.append(f"- 新增：{entry.get('title')}（{entry.get('status')}）")
        for entry in changes.get("recovered", [])[:20]:
            lines.append(f"- 恢复：{entry.get('title')}")
        long_persistent = changes.get("long_persistent", []) or []
        if long_persistent:
            lines.append("")
            lines.append(f"### 长期未解决（连续 ≥3 轮，{len(long_persistent)} 条）")
            lines.append("")
            for entry in long_persistent[:20]:
                lines.append(f"- {entry.get('title')}（{entry.get('status')}，"
                             f"连续 {entry.get('streak', 0)} 轮）")
        lines.append("")
    else:
        lines.append("## 与上轮对比")
        lines.append("")
        lines.append("首轮运行，无基线。")
        lines.append("")

    abnormal = [item for item in payload.get("items", []) if item.get("status") != "ok"]
    if abnormal:
        lines.append(f"## 入库异常（{len(abnormal)} 条）")
        lines.append("")
        lines.append("| 标题 | 类型 | 状态 | 缺集 | 说明 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for item in abnormal[:50]:
            missing = item.get("missing_local") or item.get("missing_emby") or []
            missing_text = ", ".join(missing[:8]) + ("…" if len(missing) > 8 else "")
            lines.append(
                f"| {item.get('title') or item.get('key')} | "
                f"{'电影' if item.get('media_type') == 'movie' else '剧集'} | "
                f"{item.get('status')} | {missing_text or '-'} | {item.get('detail') or '-'} |"
            )
        if len(abnormal) > 50:
            lines.append(f"| … | | | 其余 {len(abnormal) - 50} 条见 JSON | |")
        lines.append("")

    stale = [item for item in payload.get("items", []) if item.get("stale_versions")]
    if stale:
        lines.append(f"## 旧版本残留（{len(stale)} 条，仅提示不删除）")
        lines.append("")
        lines.append("同一集被多次整理，旧版本 strm 仍在本地。确认新版可播后可手动清理。")
        lines.append("")
        for item in stale[:20]:
            for path in (item.get("stale_versions") or [])[:5]:
                lines.append(f"- {item.get('title')}：{path}")
        lines.append("")

    failures = [f for f in payload.get("failures", []) if f.get("category") != "skip"]
    if failures:
        lines.append(f"## 整理失败（{len(failures)} 条，已排除幂等跳过）")
        lines.append("")
        lines.append("| 标题 | 阶段 | 分类 | 错误 |")
        lines.append("| --- | --- | --- | --- |")
        for failure in failures[:50]:
            errmsg = str(failure.get("errmsg") or "").replace("|", "/")[:100]
            lines.append(f"| {failure.get('title') or '-'} | {failure.get('stage') or '-'} | "
                         f"{failure.get('category')} | {errmsg or '-'} |")
        lines.append("")

    if meta.get("checked"):
        lines.append("## 元数据新鲜度")
        lines.append("")
        lines.append(f"- 检查近 {meta.get('window_days', 0)} 天入库 {meta.get('checked', 0)} 条")
        lines.append(f"- 可刷新（nfo 有内容但 Emby 未生效）：{len(meta.get('refreshable', []))}")
        lines.append(f"- 源数据缺失（nfo 本身没内容）：{len(meta.get('source_missing', []))}")
        if meta.get("check_episodes"):
            lines.append(f"- 分集下钻：检查 {meta.get('episodes_checked', 0)} 集，"
                         f"可刷新 {meta.get('episode_refreshable', 0)} 集，"
                         f"源缺失 {meta.get('episode_source_missing', 0)} 集")
        lines.append("")
        for entry in meta.get("refreshable", [])[:20]:
            lines.append(f"- 可刷新：{entry.get('name')}（{', '.join(entry.get('problems', []))}）")
        lines.append("")

    refreshed = payload.get("refreshed", [])
    if refreshed:
        lines.append(f"## 本轮刷新（{len(refreshed)} 条）")
        lines.append("")
        for entry in refreshed:
            flag = "成功" if entry.get("ok") else f"失败 HTTP {entry.get('status')}"
            lines.append(f"- {entry.get('name')}：{flag}")
        lines.append("")

    lines.append("## 配置摘要")
    lines.append("")
    lines.append(f"```\n{payload.get('config', '')}\n```")
    lines.append("")
    return "\n".join(lines)
