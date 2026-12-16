"""strm 缺口巡检：只看 MoviePilot 整理记录与本地文件，不碰 115。

为什么单独成一个任务：
- 完整体检要连 Emby、拉分集，重且慢；而「整理记录说成功了、本地却没 strm」
  是最常见也最该每天盯的问题，单独跑一遍只要读 MP 记录 + 扫目录。
- 全程只读，不发任何写请求，也不调用 115 接口（115 目录巡检风控风险高，
  镜像内不实现）。

判定口径与 intake 一致：以 dest 绝对路径为唯一标识，解析不出季集号就跳过。
"""
from __future__ import annotations

from typing import Any

from ..sources.moviepilot import MoviePilot, MoviePilotError
from . import intake as intake_check

GAP_STATUS = {"missing_strm", "missing_file", "dir_missing", "local_unreadable"}


def check(cfg, *, window_days: int | None = None) -> dict[str, Any]:
    days = int(window_days or cfg.window_days)
    errors: list[str] = []
    scope: dict[str, Any] = {}

    records: list[dict[str, Any]] = []
    if cfg.moviepilot.enabled:
        mp = MoviePilot(
            cfg.moviepilot.url, cfg.moviepilot.token,
            sqlite_path=cfg.moviepilot.sqlite_path,
            page_size=cfg.moviepilot.page_size,
            max_pages=cfg.moviepilot.max_pages,
            timeout=cfg.limits.http_timeout_seconds,
            retries=cfg.limits.http_retries,
        )
        try:
            records = mp.history(window_days=days)
        except MoviePilotError as exc:
            errors.append(f"MoviePilot 记录获取失败：{exc}")
    else:
        errors.append("MoviePilot 未启用，无法核对 strm 缺口")

    items = intake_check.build_items(records, library_root=cfg.roots(),
                                     window_days=days, stats=scope)
    for item in items:
        intake_check.scan_local(item)

    gaps = []
    for item in items:
        if item.status not in GAP_STATUS:
            continue
        gaps.append({
            "title": item.title or item.key,
            "media_type": item.media_type,
            "dest_dir": item.dest_dir,
            "status": item.status,
            "detail": item.detail,
            "missing": sorted(f"S{s:02d}E{e:02d}" for s, e in item.missing_local),
        })

    return {
        "window_days": days,
        "records": len(records),
        "items": len(items),
        "gaps": gaps,
        "gap_count": len(gaps),
        "scope": scope,
        "errors": errors,
    }


def render(payload: dict[str, Any]) -> str:
    lines = [f"# strm 缺口巡检 {payload.get('stamp', '')}", ""]
    lines.append(f"- 窗口：近 {payload.get('window_days', 0)} 天整理记录")
    lines.append(f"- 记录 {payload.get('records', 0)} 条，聚合条目 {payload.get('items', 0)} 个")
    lines.append(f"- 缺口 {payload.get('gap_count', 0)} 个")
    scope = payload.get("scope") or {}
    if scope.get("out_of_scope"):
        lines.append(f"- 不在媒体库根目录下的记录：{scope['out_of_scope']} 条（未核对）")
    lines.append("")

    errors = payload.get("errors") or []
    if errors:
        lines.append("## 本轮错误")
        lines.append("")
        for error in errors:
            lines.append(f"- {error}")
        lines.append("")

    gaps = payload.get("gaps") or []
    if gaps:
        lines.append("## 缺口明细")
        lines.append("")
        lines.append("| 标题 | 类型 | 状态 | 缺失 | 目录 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for gap in gaps[:100]:
            missing = ", ".join(gap.get("missing") or []) or "-"
            lines.append(
                f"| {gap.get('title')} | {'电影' if gap.get('media_type') == 'movie' else '剧集'} "
                f"| {gap.get('status')} | {missing} | {gap.get('dest_dir')} |"
            )
        if len(gaps) > 100:
            lines.append(f"| … | | | 其余 {len(gaps) - 100} 条见 JSON | |")
        lines.append("")
    else:
        lines.append("本轮未发现 strm 缺口。")
        lines.append("")
    return "\n".join(lines)