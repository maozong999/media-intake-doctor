"""入库体检核心：MoviePilot 成功记录 → 本地文件 → Emby 条目 三层核对。

判定口径：
- 以 MoviePilot 成功记录的 dest 绝对路径作为唯一标识，不用剧名。
- 剧集：期望集号优先取记录里的 seasons/episodes，取不到再解析 dest 文件名。
- 电影：只看 dest 文件是否存在、Emby 是否有对应 Movie，不解析季集号。
- 本地只看视频文件（.strm 优先），视频本体不下载、不移动。
- Emby 剧集只看 ParentIndexNumber/IndexNumber，电影只看 Path，不看文件名。
- 解析不出季集号就标 no_episode_parsed 跳过，不猜。
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

from .. import clock
from ..util import is_success

VIDEO_EXT = {
    ".strm", ".mp4", ".mkv", ".avi", ".ts", ".m2ts", ".mov", ".wmv",
    ".flv", ".webm", ".rmvb", ".iso", ".mpg", ".mpeg",
}

# 集号解析：按可靠性从高到低
_PATTERNS = [
    re.compile(r"[Ss](\d{1,2})[\s._-]?[Ee][Pp]?(\d{1,4})"),
    re.compile(r"(?<![A-Za-z0-9])(\d{1,2})[xX](\d{1,4})(?![0-9])"),
    re.compile(r"第\s*(\d{1,4})\s*[集话話]"),
    re.compile(r"(?<![A-Za-z0-9])[Ee][Pp]?[\s._-]?(\d{1,4})(?![0-9])"),
]
_SEASON_ONLY = re.compile(r"[Ss](\d{1,2})(?![0-9])")
_EPISODE_ONLY = re.compile(r"[Ee][Pp]?[\s._-]?(\d{1,4})(?![0-9])")
_MULTI_EP = re.compile(r"[Ee][Pp]?(\d{1,4})\s*[-~]\s*[EeEe]?[Pp]?(\d{1,4})")

# 目录不可用 / 无法判定时，缺集没有意义
_BROKEN = {"dir_missing", "local_unreadable", "no_episode_parsed", "missing_file"}


@dataclass
class IntakeItem:
    key: str
    title: str = ""
    year: str = ""
    media_type: str = "tv"
    dest_dir: str = ""
    dest_file: str = ""
    expected: set[tuple[int, int]] = field(default_factory=set)
    local: set[tuple[int, int]] = field(default_factory=set)
    emby: set[tuple[int, int]] = field(default_factory=set)
    local_files: list[str] = field(default_factory=list)
    emby_item_id: str = ""
    emby_series_id: str = ""
    emby_series_name: str = ""
    status: str = "ok"
    detail: str = ""
    source_ids: list[str] = field(default_factory=list)
    cms_seen: bool | None = None
    # 同一集被多次整理时，被新版本取代的旧目标路径（只报告，不删文件）
    stale_versions: list[str] = field(default_factory=list)

    @property
    def missing_local(self) -> set[tuple[int, int]]:
        if self.status in _BROKEN:
            return set()
        return self.expected - self.local

    @property
    def missing_emby(self) -> set[tuple[int, int]]:
        if self.status in _BROKEN:
            return set()
        return self.expected - self.emby

    @property
    def abnormal(self) -> bool:
        return self.status != "ok"

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "title": self.title,
            "year": self.year,
            "media_type": self.media_type,
            "dest_dir": self.dest_dir,
            "dest_file": self.dest_file,
            "expected": sorted(f"S{s:02d}E{e:02d}" for s, e in self.expected),
            "local": sorted(f"S{s:02d}E{e:02d}" for s, e in self.local),
            "emby": sorted(f"S{s:02d}E{e:02d}" for s, e in self.emby),
            "missing_local": sorted(f"S{s:02d}E{e:02d}" for s, e in self.missing_local),
            "missing_emby": sorted(f"S{s:02d}E{e:02d}" for s, e in self.missing_emby),
            "local_files": self.local_files[:20],
            "emby_item_id": self.emby_item_id,
            "emby_series_id": self.emby_series_id,
            "status": self.status,
            "detail": self.detail,
            "cms_seen": self.cms_seen,
            "stale_versions": self.stale_versions[:10],
        }


# ---------------- 解析 ----------------

def parse_episode(text: str) -> tuple[int, int] | None:
    """从文件名解析季集号，解析不出返回 None（不猜）。"""
    if not text:
        return None
    name = os.path.basename(text)
    for pattern in _PATTERNS:
        match = pattern.search(name)
        if match:
            groups = match.groups()
            if len(groups) == 2:
                return int(groups[0]), int(groups[1])
            return 1, int(groups[0])
    return None


def parse_episode_range(text: str) -> list[tuple[int, int]]:
    """支持 S01E02E03、S01E02-E04 这类多集。"""
    if not text:
        return []
    name = os.path.basename(text)
    season_match = _SEASON_ONLY.search(name)
    season = int(season_match.group(1)) if season_match else 1

    multi = _MULTI_EP.search(name)
    if multi:
        start, end = int(multi.group(1)), int(multi.group(2))
        if 0 < start <= end <= start + 50:
            return [(season, ep) for ep in range(start, end + 1)]

    episodes = [int(m.group(1)) for m in _EPISODE_ONLY.finditer(name)]
    episodes = [ep for ep in episodes if 0 < ep < 2000]
    if episodes:
        return [(season, ep) for ep in sorted(set(episodes))]

    single = parse_episode(name)
    return [single] if single else []


def parse_mpl_fields(record: dict[str, Any]) -> list[tuple[int, int]]:
    """解析 MoviePilot 记录的 seasons / episodes 字段。"""
    seasons_raw = str(record.get("seasons") or "").strip()
    episodes_raw = str(record.get("episodes") or "").strip()
    if not episodes_raw:
        return []

    season_numbers = [int(n) for n in re.findall(r"\d{1,2}", seasons_raw)] or [1]
    episode_numbers = [int(n) for n in re.findall(r"\d{1,4}", episodes_raw)]
    if not episode_numbers:
        return []

    result: list[tuple[int, int]] = []
    for season in season_numbers:
        for episode in episode_numbers:
            if 0 < episode < 2000:
                result.append((season, episode))
    return sorted(set(result))


# ---------------- 路径与时间 ----------------

def under(path: str, root: str) -> bool:
    """安全的前缀判断：/media2 不算在 /media 下。"""
    if not path or not root:
        return False
    path = path.rstrip("/")
    root = root.rstrip("/")
    return path == root or path.startswith(root + os.sep)


def _parse_time(raw: Any) -> datetime | None:
    """把 MoviePilot 的时间字段解析成 UTC+8 的 naive datetime。

    MoviePilot 的 date 是本地时间（无时区），旧实现按 UTC 解释，
    导致窗口整体偏移 8 小时，凌晨整理的记录会被漏掉。
    """
    if not raw:
        return None
    text = str(raw).strip().replace("Z", "+00:00")
    parsed: datetime | None = None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
            try:
                parsed = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
    if parsed is None:
        return None
    if parsed.tzinfo is not None:
        # 带时区的统一换算到本工具时区，再去掉 tzinfo，与 clock.now() 同基准
        parsed = clock.to_local(parsed)
    return parsed


def _in_window(record: dict[str, Any], since: datetime) -> bool:
    parsed = _parse_time(record.get("date") or record.get("updated_at"))
    if parsed is None:
        return True  # 无时间字段时不做窗口过滤，交给上层限制条数
    return parsed >= since


# ---------------- 采集 ----------------

def build_items(records: Iterable[dict[str, Any]], *,
                library_root: str | Iterable[str],
                window_days: int,
                stats: dict[str, Any] | None = None) -> list[IntakeItem]:
    """把成功记录聚合成待核对条目，按 dest 目录分组。

    library_root 支持多个根目录（例如 /media/movies 与 /media2/tv）。
    不在任何根目录下的记录不再静默丢弃，而是计入 stats["out_of_scope"]，
    否则「路径没对上」会被误读成「一切正常」。
    """
    roots = [library_root] if isinstance(library_root, str) else list(library_root)
    roots = [r.rstrip("/") for r in roots if r]
    since = clock.now() - timedelta(days=window_days)
    grouped: dict[str, IntakeItem] = {}
    if stats is not None:
        stats.setdefault("out_of_scope", 0)
        stats.setdefault("no_dest", 0)

    # 同一 (目录, 集号) 的最新整理记录，用于识别被取代的旧版本
    latest: dict[tuple[str, tuple[int, int]], tuple[Any, str]] = {}

    for record in records:
        if not is_success(record.get("status")):
            continue
        if not _in_window(record, since):
            continue

        dest = str(record.get("dest") or "").strip()
        if not dest:
            if stats is not None:
                stats["no_dest"] += 1
            continue

        media_type = "movie" if str(record.get("type") or "").lower() == "movie" else "tv"
        has_ext = bool(os.path.splitext(dest)[1])
        if media_type == "movie":
            dest_file = dest
            dest_dir = os.path.dirname(dest) or dest
        else:
            dest_dir = os.path.dirname(dest) if has_ext else dest
            dest_file = dest if has_ext else ""

        if not any(under(dest_dir, root) for root in roots):
            if stats is not None:
                stats["out_of_scope"] += 1
            continue

        item = grouped.get(dest_dir)
        if item is None:
            item = IntakeItem(
                key=dest_dir,
                title=str(record.get("title") or ""),
                year=str(record.get("year") or ""),
                media_type=media_type,
                dest_dir=dest_dir,
                dest_file=dest_file,
            )
            grouped[dest_dir] = item
        elif not item.dest_file and dest_file:
            item.dest_file = dest_file

        item.source_ids.append(str(record.get("id") or ""))
        if media_type == "tv":
            expected = parse_mpl_fields(record)
            if not expected:
                expected = parse_episode_range(dest)
            item.expected.update(expected)
            stamp = _parse_time(record.get("date"))
            for episode in expected:
                slot = (dest_dir, episode)
                prev = latest.get(slot)
                if prev is None:
                    latest[slot] = (stamp, dest)
                    continue
                prev_stamp, prev_dest = prev
                if prev_dest == dest:
                    continue
                # 时间可比较时以新者为准；时间缺失时保守保留先到的，另一条记为旧版本
                if stamp is not None and prev_stamp is not None and stamp > prev_stamp:
                    item.stale_versions.append(prev_dest)
                    latest[slot] = (stamp, dest)
                    # 新版本胜出：条目展示的文件同步换成最新整理的那份
                    item.dest_file = dest
                else:
                    item.stale_versions.append(dest)

    return list(grouped.values())


def _video_files(path: Path, *, depth: int = 0) -> list[Path]:
    """列出目录下的视频文件，depth 控制向下递归层数。"""
    found: list[Path] = []
    try:
        entries = list(path.iterdir())
    except OSError:
        raise
    for entry in entries:
        try:
            if entry.is_file() and entry.suffix.lower() in VIDEO_EXT:
                found.append(entry)
            elif depth > 0 and entry.is_dir():
                found.extend(_video_files(entry, depth=depth - 1))
        except OSError:
            continue
    return found


def scan_local(item: IntakeItem) -> None:
    """扫描本地文件，只读。剧集递归一层，兼容 dest 指向剧根目录的情况。"""
    path = Path(item.dest_dir)
    if not path.is_dir():
        item.status = "dir_missing"
        item.detail = "目标目录不存在"
        return

    try:
        files = _video_files(path, depth=0 if item.media_type == "movie" else 1)
    except OSError as exc:
        item.status = "local_unreadable"
        item.detail = f"目录读取失败：{exc.__class__.__name__}"
        return

    item.local_files = [str(f) for f in files]

    if item.media_type == "movie":
        if not files:
            item.status = "missing_file"
            item.detail = "目录内无视频文件"
        return

    found: set[tuple[int, int]] = set()
    for file in files:
        found.update(parse_episode_range(file.name))
    item.local = found

    if not item.expected:
        item.status = "no_episode_parsed"
        item.detail = "无法解析季集号，跳过核对"
    elif item.missing_local:
        item.status = "missing_strm"
        item.detail = f"本地缺 {len(item.missing_local)} 集"


def mark_emby_skipped(items: list[IntakeItem], reason: str) -> None:
    """Emby 本轮没比对时，必须显式标注。

    旧实现直接跳过比对，条目状态停留在本地扫描结果，报告里
    「Emby 缺集 0」是假绿，比不报更危险。
    """
    for item in items:
        if item.status in _BROKEN:
            continue
        item.status = "emby_skipped"
        item.detail = reason


def summarize(items: list[IntakeItem]) -> dict[str, Any]:
    counts: dict[str, int] = {}
    for item in items:
        counts[item.status] = counts.get(item.status, 0) + 1

    # 只统计「当前状态就是缺 strm / 缺 Emby」的条目，避免同一集被两边重复计数
    missing_strm = sum(len(item.missing_local) for item in items
                       if item.status == "missing_strm")
    missing_emby = sum(len(item.missing_emby) for item in items
                       if item.status == "missing_emby")
    ok = sum(1 for item in items if item.status == "ok")

    return {
        "total": len(items),
        "ok": ok,
        "tv": sum(1 for item in items if item.media_type == "tv"),
        "movie": sum(1 for item in items if item.media_type == "movie"),
        "missing_strm": missing_strm,
        "missing_emby": missing_emby,
        "missing_file": counts.get("missing_file", 0),
        "dir_missing": counts.get("dir_missing", 0),
        "local_unreadable": counts.get("local_unreadable", 0),
        "no_episode_parsed": counts.get("no_episode_parsed", 0),
        "emby_skipped": counts.get("emby_skipped", 0),
        "cms_missing": sum(1 for item in items if item.cms_seen is False),
        "by_status": counts,
    }

def attach_series(items: list[IntakeItem], series: list[dict[str, Any]],
                  movies: list[dict[str, Any]] | None = None) -> list[str]:
    """只挂 Series / Movie，返回需要拉取分集的 series id。

    拆成两步是为了避免对全库每个剧集都请求一次分集列表：
    先按 Path 前缀匹配出真正相关的剧，再只拉这些剧的分集。
    """
    series_by_path = sorted(
        ((str(entry.get("Path") or "").rstrip("/"), entry) for entry in series
         if entry.get("Path")),
        key=lambda pair: len(pair[0]), reverse=True,
    )
    movie_by_path: dict[str, dict[str, Any]] = {}
    movie_by_dir: dict[str, dict[str, Any]] = {}
    for entry in movies or []:
        path = str(entry.get("Path") or "").rstrip("/")
        if not path:
            continue
        movie_by_path[path] = entry
        movie_by_dir.setdefault(os.path.dirname(path), entry)

    need: list[str] = []
    for item in items:
        if item.status in _BROKEN:
            continue
        if item.media_type == "movie":
            matched = movie_by_path.get(item.dest_file.rstrip("/")) \
                or movie_by_dir.get(item.dest_dir.rstrip("/"))
            if matched is None:
                item.status = "missing_emby"
                item.detail = "Emby 未收录该电影"
                continue
            item.emby_item_id = str(matched.get("Id") or "")
            item.emby_series_name = str(matched.get("Name") or "")
            item.status = "ok"
            item.detail = ""
            continue

        matched = None
        for path, entry in series_by_path:
            if item.dest_dir == path or item.dest_dir.startswith(path + "/"):
                matched = entry
                break
        if matched is None:
            item.status = "missing_emby"
            item.detail = "Emby 未收录该剧"
            continue
        item.emby_series_id = str(matched.get("Id") or "")
        item.emby_item_id = item.emby_series_id
        item.emby_series_name = str(matched.get("Name") or "")
        need.append(item.emby_series_id)
    return sorted(set(need))


def attach_episodes(items: list[IntakeItem],
                    episodes_by_series: dict[str, list[dict[str, Any]]]) -> None:
    """把分集挂到条目上并给出最终状态。"""
    for item in items:
        if item.media_type != "tv" or not item.emby_series_id:
            continue
        if item.status in _BROKEN:
            continue
        found: set[tuple[int, int]] = set()
        for episode in episodes_by_series.get(item.emby_series_id, []):
            season = episode.get("ParentIndexNumber")
            number = episode.get("IndexNumber")
            if isinstance(season, int) and isinstance(number, int):
                found.add((season, number))
        item.emby = found

        if item.missing_local:
            item.status = "missing_strm"
            item.detail = f"本地缺 {len(item.missing_local)} 集"
        elif item.missing_emby:
            item.status = "missing_emby"
            item.detail = f"Emby 缺 {len(item.missing_emby)} 集"
        else:
            item.status = "ok"
            item.detail = ""
