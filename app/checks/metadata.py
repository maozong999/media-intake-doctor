"""元数据新鲜度检测：区分「nfo 有内容但 Emby 未生效」与「源数据缺失」。

只有前者才值得刷新；后者刷新是无效折腾，只报告。
"""
from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

PLACEHOLDER_TITLES = {"", "未知", "unknown", "n/a", "none", "null"}


@dataclass
class MetaIssue:
    item_id: str
    name: str
    kind: str          # nfo_ready / source_missing
    problems: list[str] = field(default_factory=list)
    nfo_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "name": self.name,
            "kind": self.kind,
            "problems": self.problems,
            "nfo_path": self.nfo_path,
        }


def _recent(item: dict[str, Any], since: datetime) -> bool:
    raw = item.get("DateCreated") or ""
    if not raw:
        return False
    text = str(raw).replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed >= since


def _read_nfo(path: Path) -> dict[str, Any]:
    """读取 nfo，返回关键字段。解析失败返回空 dict。"""
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError):
        return {}

    def text(tag: str) -> str:
        node = root.find(tag)
        return (node.text or "").strip() if node is not None else ""

    return {
        "title": text("title"),
        "plot": text("plot"),
        "year": text("year"),
        "tmdb": text("tmdbid"),
        "imdb": text("imdbid"),
        "tvdb": text("tvdbid"),
        "has_fanart": root.find("fanart") is not None,
        "has_thumb": root.find("thumb") is not None,
    }


def _find_nfo(item: dict[str, Any]) -> Path | None:
    raw_path = str(item.get("Path") or "")
    if not raw_path:
        return None
    base = Path(raw_path)
    candidates = [base.with_suffix(".nfo")]
    if base.is_dir():
        candidates.append(base / "tvshow.nfo")
        candidates.append(base / "movie.nfo")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def check(items: list[dict[str, Any]], *, window_days: int = 7) -> list[MetaIssue]:
    """items 为 Emby 的 Series 或 Movie 列表。"""
    since = datetime.now(timezone.utc) - timedelta(days=window_days)
    issues: list[MetaIssue] = []

    for item in items:
        if not _recent(item, since):
            continue

        name = str(item.get("Name") or "")
        item_id = str(item.get("Id") or "")
        overview = str(item.get("Overview") or "").strip()
        tags = item.get("ImageTags") or {}
        provider_ids = item.get("ProviderIds") or {}
        media_sources = item.get("MediaSources") or []

        emby_problems: list[str] = []
        if name.strip().lower() in PLACEHOLDER_TITLES:
            emby_problems.append("标题为占位")
        if not overview:
            emby_problems.append("简介为空")
        if not tags.get("Primary"):
            emby_problems.append("缺主图")
        if not tags.get("Backdrop") and not tags.get("Thumb"):
            emby_problems.append("缺背景图")
        if not any(provider_ids.get(key) for key in ("Tmdb", "Imdb", "Tvdb")):
            emby_problems.append("缺外部 ID")
        if media_sources and not any(src.get("MediaStreams") for src in media_sources):
            emby_problems.append("媒体流未探测")

        if not emby_problems:
            continue

        nfo_path = _find_nfo(item)
        nfo = _read_nfo(nfo_path) if nfo_path else {}

        nfo_ready = bool(
            nfo and (
                (nfo.get("plot") and len(nfo["plot"]) > 10)
                or nfo.get("tmdb") or nfo.get("imdb") or nfo.get("tvdb")
            )
        )

        issues.append(MetaIssue(
            item_id=item_id,
            name=name,
            kind="nfo_ready" if nfo_ready else "source_missing",
            problems=emby_problems,
            nfo_path=str(nfo_path) if nfo_path else "",
        ))

    return issues


def summarize(issues: list[MetaIssue]) -> dict[str, Any]:
    ready = [issue for issue in issues if issue.kind == "nfo_ready"]
    missing = [issue for issue in issues if issue.kind == "source_missing"]
    return {
        "total": len(issues),
        "nfo_ready": len(ready),
        "source_missing": len(missing),
        "refreshable": [issue.to_dict() for issue in ready],
        "unfixable": [issue.to_dict() for issue in missing],
    }