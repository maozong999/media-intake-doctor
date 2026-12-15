"""入库体检核心：MoviePilot 成功记录 → 本地 strm → Emby Episode 三层核对。

判定口径（与任务说明 v2 一致）：
- 以 MoviePilot 成功记录的 dest 目录绝对路径作为唯一标识，不用剧名。
- 期望集号优先取记录里的 seasons/episodes 字段，取不到再解析 dest 文件名。
- 本地只看 .strm（视频本体不下载、不移动）。
- Emby 只看 Episode 的 ParentIndexNumber/IndexNumber，不看文件名。
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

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


@dataclass
class EpisodeRef:
    season: int
    episode: int

    def __str__(self) -> str:
        return f"S{self.season:02d}E{self.episode:02d}"


@dataclass
class IntakeItem:
    key: str
    title: str = ""
    year: str = ""
    media_type: str = "tv"
    dest_dir: str = ""
    expected: set[tuple[int, int]] = field(default_factory=set)
    local: set[tuple[int, int]] = field(default_factory=set)
    emby: set[tuple[int, int]] = field(default_factory=set)
    emby_series_id: str = ""
    emby_series_name: str = ""
    status: str = "ok"
    detail: str = ""
    source_ids: list[str] = field(default_factory=list)

    @property
    def missing_local(self) -> set[tuple[int, int]]:
        # 目录本身不可用时，缺集没有意义，避免报告误导
        if self.status in {"dir_missing", "local_unreadable", "no_episode_parsed"}:
            return set()
        return self.expected - self.local

    @property
    def missing_emby(self) -> set[tuple[int, int]]:
        if self.status in {"dir_missing", "local_unreadable", "no_episode_parsed"}:
            return set()
        return self.expected - self.emby

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "title": self.title,
            "year": self.year,
            "media_type": self.media_type,
            "dest_dir": self.dest_dir,
            "expected": sorted(f"S{s:02d}E{e:02d}" for s, e in self.expected),
            "local": sorted(f"S{s:02d}E{e:02d}" for s, e in self.local),
            "emby": sorted(f"S{s:02d}E{e:02d}" for s, e in self.emby),
            "missing_local": sorted(f"S{s:02d}E{e:02d}" for s, e in self.missing_local),
            "missing_emby": sorted(f"S{s:02d}E{e:02d}" for s, e in self.missing_emby),
            "emby_series_id": self.emby_series_id,
            "status": self.status,
            "detail": self.detail,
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


# ---------------- 采集 ----------------

def _in_window(record: dict[str, Any], since: datetime) -> bool:
    raw = record.get("date") or record.get("updated_at") or ""
    if not raw:
        return True  # 无时间字段时不做窗口过滤，交给上层限制条数
    text = str(raw).replace("Z", "+00:00")
    for fmt in (None, "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            parsed = datetime.fromisoformat(text) if fmt is None else datetime.strptime(text, fmt)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed >= since
        except ValueError:
            continue
    return True


def build_items(records: Iterable[dict[str, Any]], *, library_root: str,
                window_days: int) -> list[IntakeItem]:
    """把成功记录聚合成待核对条目，按 dest 目录分组。"""
    since = datetime.now(timezone.utc) - timedelta(days=window_days)
    grouped: dict[str, IntakeItem] = {}

    for record in records:
        if str(record.get("status")) not in {"1", "True", "true"}:
            continue
        if not _in_window(record, since):
            continue

        dest = str(record.get("dest") or "").strip()
        if not dest:
            continue
        dest_dir = os.path.dirname(dest) if os.path.splitext(dest)[1] else dest
        if not dest_dir.startswith(library_root):
            continue

        item = grouped.get(dest_dir)
        if item is None:
            item = IntakeItem(
                key=dest_dir,
                title=str(record.get("title") or ""),
                year=str(record.get("year") or ""),
                media_type="movie" if str(record.get("type") or "").lower() == "movie" else "tv",
                dest_dir=dest_dir,
            )
            grouped[dest_dir] = item

        item.source_ids.append(str(record.get("id") or ""))
        expected = parse_mpl_fields(record)
        if not expected:
            expected = parse_episode_range(dest)
        item.expected.update(expected)

    return list(grouped.values())


def scan_local(item: IntakeItem) -> None:
    """扫描本地目录的 .strm，只读。"""
    path = Path(item.dest_dir)
    if not path.is_dir():
        item.status = "dir_missing"
        item.detail = "目标目录不存在"
        return

    found: set[tuple[int, int]] = set()
    try:
        for entry in path.iterdir():
            if not entry.is_file():
                continue
            if entry.suffix.lower() not in VIDEO_EXT:
                continue
            found.update(parse_episode_range(entry.name))
    except OSError as exc:
        item.status = "local_unreadable"
        item.detail = f"目录读取失败：{exc.__class__.__name__}"
        return

    item.local = found
    if not item.expected:
        item.status = "no_episode_parsed"
        item.detail = "无法解析季集号，跳过核对"
    elif item.missing_local:
        item.status = "missing_strm"
        item.detail = f"本地缺 {len(item.missing_local)} 集"


def match_emby(items: list[IntakeItem], series: list[dict[str, Any]],
               episodes_by_series: dict[str, list[dict[str, Any]]]) -> None:
    """按 Path 前缀把 Emby 剧集挂到条目上，再比对集号。"""
    series_by_path: list[tuple[str, dict[str, Any]]] = []
    for entry in series:
        path = str(entry.get("Path") or "").rstrip("/")
        if path:
            series_by_path.append((path, entry))
    series_by_path.sort(key=lambda pair: len(pair[0]), reverse=True)

    for item in items:
        if item.status in {"dir_missing", "local_unreadable", "no_episode_parsed"}:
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
        item.emby_series_name = str(matched.get("Name") or "")
        found: set[tuple[int, int]] = set()
        for episode in episodes_by_series.get(item.emby_series_id, []):
            season = episode.get("ParentIndexNumber")
            number = episode.get("IndexNumber")
            if isinstance(season, int) and isinstance(number, int):
                found.add((season, number))
        item.emby = found

        if item.missing_local:
            # 本地缺是根因，优先于 Emby 缺集
            item.status = "missing_strm"
            item.detail = f"本地缺 {len(item.missing_local)} 集"
        elif item.missing_emby:
            item.status = "missing_emby"
            item.detail = f"Emby 缺 {len(item.missing_emby)} 集"
        else:
            item.status = "ok"
            item.detail = ""


def summarize(items: list[IntakeItem]) -> dict[str, Any]:
    counts: dict[str, int] = {}
    for item in items:
        counts[item.status] = counts.get(item.status, 0) + 1

    # 缺本地 / 缺 Emby 独立计数：同一条目可能两者都缺
    missing_strm = sum(1 for item in items if item.missing_local)
    missing_emby = sum(1 for item in items if item.missing_emby)
    broken = {"dir_missing", "local_unreadable", "no_episode_parsed"}
    ok = sum(
        1 for item in items
        if item.status not in broken and not item.missing_local and not item.missing_emby
    )

    return {
        "total": len(items),
        "ok": ok,
        "missing_strm": missing_strm,
        "missing_emby": missing_emby,
        "dir_missing": counts.get("dir_missing", 0),
        "local_unreadable": counts.get("local_unreadable", 0),
        "no_episode_parsed": counts.get("no_episode_parsed", 0),
        "by_status": counts,
    }