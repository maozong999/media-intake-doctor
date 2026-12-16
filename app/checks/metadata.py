"""元数据新鲜度：近 N 天入库的条目，Emby 里是不是真的读到了 nfo。

只区分两种情况，不做模糊判断：
- nfo 里有内容（简介/标题/外部 ID），Emby 却是空的 → 可刷新，刷新能修好
- nfo 本身就没内容 → 源数据缺失，刷新也没用，只能等刮削源补数据

这样避免「一有问题就全库刷新」，把 Emby 打满还修不好。
"""
from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

from .. import clock

NFO_NAMES = ("tvshow.nfo", "movie.nfo", "season.nfo")


def _parse_time(raw: Any) -> datetime | None:
    if not raw:
        return None
    text = str(raw).strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = clock.to_local(parsed)
    return parsed


def _find_nfo(path: str, media_type: str) -> Path | None:
    """按 Emby 的 Path 找本地 nfo。剧集看目录，电影看同名文件。"""
    if not path:
        return None
    target = Path(path)
    if media_type == "movie":
        base = target.with_suffix(".nfo")
        if base.is_file():
            return base
        folder = target.parent
    else:
        folder = target if target.is_dir() else target.parent

    for name in NFO_NAMES:
        candidate = folder / name
        if candidate.is_file():
            return candidate
    return None


def _nfo_content(path: Path | None) -> dict[str, Any]:
    """读 nfo 的关键字段。解析失败按「无内容」处理，不抛异常。"""
    empty = {"plot": "", "title": "", "uniqueids": [], "thumb": ""}
    if path is None:
        return empty
    try:
        root = ET.parse(str(path)).getroot()
    except (ET.ParseError, OSError):
        return empty

    def text_of(tag: str) -> str:
        node = root.find(tag)
        return (node.text or "").strip() if node is not None else ""

    uniqueids: list[str] = []
    for node in root.findall("uniqueid"):
        value = (node.text or "").strip()
        if value:
            uniqueids.append(value)
    for tag in ("tmdbid", "imdbid", "tvdbid"):
        value = text_of(tag)
        if value:
            uniqueids.append(value)

    return {
        "plot": text_of("plot"),
        "title": text_of("title"),
        "uniqueids": uniqueids,
        "thumb": text_of("thumb"),
    }


def _problems(item: dict[str, Any]) -> list[str]:
    """Emby 侧缺什么。只列真正影响观看体验的字段。"""
    found: list[str] = []
    if not str(item.get("Overview") or "").strip():
        found.append("无简介")
    if not (item.get("ImageTags") or {}):
        found.append("无图片")
    if not (item.get("ProviderIds") or {}):
        found.append("无外部 ID")
    if not (item.get("MediaSources") or []):
        found.append("媒体流未探测")
    return found


def _find_episode_nfo(path: str) -> Path | None:
    """分集 nfo 与视频同名，不能用剧级 tvshow.nfo 代替。"""
    if not path:
        return None
    candidate = Path(path).with_suffix(".nfo")
    return candidate if candidate.is_file() else None


def _episode_problems(entry: dict[str, Any]) -> list[str]:
    """分集级问题：标题占位、简介为空、无剧照。"""
    problems: list[str] = []
    name = str(entry.get("Name") or "").strip()
    index = entry.get("IndexNumber")
    placeholders = {"", f"第{index}集", f"第 {index} 集", f"Episode {index}",
                    f"Episode #{index}"}
    if name in placeholders:
        problems.append("title_placeholder")
    if not str(entry.get("Overview") or "").strip():
        problems.append("overview_empty")
    tags = entry.get("ImageTags") or {}
    if not isinstance(tags, dict) or not tags.get("Primary"):
        problems.append("no_thumb")
    return problems


def check(emby, *, window_days: int, library_root: str | Iterable[str],
          deadline=None, errors: list[str] | None = None,
          check_episodes: bool = True) -> dict[str, Any]:
    """检查近 window_days 天入库条目的元数据。

    check_episodes=True 时对剧集下钻到分集：剧级元数据正常但分集标题占位、
    简介为空、无剧照的情况很常见，只看剧级会漏掉。
    """
    errors = errors if errors is not None else []
    roots = [library_root] if isinstance(library_root, str) else list(library_root)
    roots = [root.rstrip("/") for root in roots if root]
    since = clock.now() - timedelta(days=window_days)
    stats: dict[str, Any] = {
        "checked": 0, "window_days": window_days,
        "refreshable": [], "source_missing": [],
        "no_nfo": 0, "ok": 0,
        "episodes_checked": 0, "episode_refreshable": 0,
        "episode_source_missing": 0, "check_episodes": bool(check_episodes),
    }

    try:
        series = emby.series()
        movies = emby.movies()
    except Exception as exc:  # noqa: BLE001 - 数据源异常统一降级
        errors.append(f"元数据检测跳过：Emby 列表查询失败（{exc.__class__.__name__}）")
        return stats

    candidates: list[tuple[str, dict[str, Any]]] = []
    for entry in series:
        candidates.append(("tv", entry))
    for entry in movies:
        candidates.append(("movie", entry))

    for media_type, entry in candidates:
        if deadline is not None and deadline.expired():
            errors.append("整轮超时，元数据检测未完成")
            break
        created = _parse_time(entry.get("DateCreated"))
        if created is None or created < since:
            continue
        path = str(entry.get("Path") or "")
        if roots and not any(path == root or path.startswith(root + os.sep) for root in roots):
            continue

        stats["checked"] += 1
        problems = _problems(entry)
        # 分集问题与剧级问题相互独立：剧级正常不代表分集正常，反之亦然
        if media_type == "tv" and check_episodes:
            _check_episodes(emby, entry, stats, deadline, errors)
        if not problems:
            stats["ok"] += 1
            continue

        nfo_path = _find_nfo(path, media_type)
        content = _nfo_content(nfo_path)
        has_content = bool(content["plot"] or content["title"] or content["uniqueids"])

        record = {
            "id": str(entry.get("Id") or ""),
            "name": str(entry.get("Name") or ""),
            "type": media_type,
            "problems": problems,
            "nfo": str(nfo_path) if nfo_path else "",
        }
        if has_content:
            stats["refreshable"].append(record)
        else:
            if nfo_path is None:
                stats["no_nfo"] += 1
            stats["source_missing"].append(record)

    return stats


def _check_episodes(emby, entry: dict[str, Any], stats: dict[str, Any],
                    deadline, errors: list[str]) -> None:
    """对一部剧下钻分集。单剧失败只记一条错误，不影响其他剧。"""
    series_id = str(entry.get("Id") or "")
    if not series_id:
        return
    if deadline is not None and deadline.expired():
        return
    try:
        episodes = emby.episodes(series_id)
    except Exception as exc:  # noqa: BLE001 - 单剧失败降级
        errors.append(
            f"分集元数据检测跳过：{entry.get('Name') or series_id}"
            f"（{exc.__class__.__name__}）"
        )
        return

    for episode in episodes:
        stats["episodes_checked"] += 1
        problems = _episode_problems(episode)
        if not problems:
            continue
        path = str(episode.get("Path") or "")
        nfo_path = _find_episode_nfo(path)
        content = _nfo_content(nfo_path)
        # nfo 里写着「第 N 集」等于没写：占位标题不能算作可刷新内容
        index = episode.get("IndexNumber")
        title = str(content["title"] or "").strip()
        placeholder_titles = {"", f"第{index}集", f"第 {index} 集",
                              f"Episode {index}", f"Episode #{index}"}
        has_content = bool(content["plot"]) or (bool(title) and title not in placeholder_titles)
        record = {
            "id": str(episode.get("Id") or ""),
            "name": f"{entry.get('Name') or ''} "
                    f"S{episode.get('ParentIndexNumber') or 0:02d}"
                    f"E{episode.get('IndexNumber') or 0:02d}",
            "type": "episode",
            "problems": problems,
            "nfo": str(nfo_path) if nfo_path else "",
        }
        if has_content:
            stats["refreshable"].append(record)
            stats["episode_refreshable"] += 1
        else:
            stats["source_missing"].append(record)
            stats["episode_source_missing"] += 1
