"""离线演示：不连 MoviePilot / Emby，用内置假数据跑完整核对链路。

用途是让新用户在不配置任何服务的情况下，先确认镜像能跑、报告长什么样。
演示数据全部写在临时目录，跑完即删，不碰真实媒体库，也不发通知。
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

from . import clock, report, todo
from .checks import intake


def _fake_records(root: Path) -> list[dict[str, Any]]:
    now = clock.now().strftime("%Y-%m-%d %H:%M:%S")
    tv_dir = root / "示例剧 (2026)"
    movie_file = root / "示例电影 (2026)" / "示例电影.2026.mkv"
    return [
        {
            "id": "demo-1", "title": "示例剧", "year": "2026", "type": "tv",
            "dest": str(tv_dir), "status": 1, "date": now,
            "seasons": "Season 1", "episodes": "1,2,3",
        },
        {
            "id": "demo-2", "title": "示例电影", "year": "2026", "type": "movie",
            "dest": str(movie_file), "status": 1, "date": now,
        },
        {
            "id": "demo-3", "title": "示例剧", "year": "2026", "type": "tv",
            "dest": str(tv_dir), "status": 0, "date": now,
            "errmsg": "源文件不存在：/downloads/示例剧.S01E04.mkv",
        },
    ]


class DemoError(RuntimeError):
    """演示模式无法创建临时目录。"""


def _tmpdir() -> tempfile.TemporaryDirectory:
    """只读 rootfs 下 /tmp 可能不可写，按顺序找第一个可写目录。"""
    for base in (os.environ.get("TMPDIR"), "/tmp", "/config", "."):
        if not base:
            continue
        try:
            return tempfile.TemporaryDirectory(prefix="mid-demo-", dir=base)
        except OSError:
            continue
    raise DemoError(
        "演示模式需要可写临时目录。只读 rootfs 请加 --tmpfs /tmp:size=16m，"
        "或设置 TMPDIR 指向可写目录。"
    )


def run(report_dir: str | None = None) -> int:
    with _tmpdir() as tmp:
        root = Path(tmp) / "media"
        season = root / "示例剧 (2026)" / "Season 1"
        season.mkdir(parents=True)
        (season / "示例剧.S01E01.mkv").write_text("demo", encoding="utf-8")
        (season / "示例剧.S01E02.mkv").write_text("demo", encoding="utf-8")
        movie_dir = root / "示例电影 (2026)"
        movie_dir.mkdir()
        movie_file = movie_dir / "示例电影.2026.mkv"
        movie_file.write_text("demo", encoding="utf-8")

        records = _fake_records(root)
        scope: dict[str, Any] = {}
        items = intake.build_items(records, library_root=str(root),
                                   window_days=2, stats=scope)
        for item in items:
            intake.scan_local(item)

        need = intake.attach_series(
            items,
            [{"Id": "demo-series", "Name": "示例剧", "Path": str(root / "示例剧 (2026)")}],
            [{"Id": "demo-movie", "Name": "示例电影", "Path": str(movie_file)}],
        )
        intake.attach_episodes(items, {
            "demo-series": [
                {"ParentIndexNumber": 1, "IndexNumber": 1},
                {"ParentIndexNumber": 1, "IndexNumber": 2},
            ],
        })

        payload: dict[str, Any] = {
            "stamp": clock.now().strftime("%Y-%m-%d %H:%M:%S"),
        "duration_seconds": 0.0,
            "version": report.VERSION,
            "dry_run": True,
            "demo": True,
            "summary": {**intake.summarize(items), **scope},
            "items": [item.to_dict() for item in items],
            "failures": [{
                "title": "示例剧", "category": "permanent",
                "errmsg": "源文件不存在：/downloads/示例剧.S01E04.mkv",
            }],
            "metadata": {"checked": 0, "refreshable": [], "source_missing": []},
            "cms": {"enabled": False},
            "changes": {"has_baseline": False},
            "refreshed": [],
            "errors": [],
            "config": f"demo 模式（未连接任何服务，时区 {clock.offset_label()}）",
        }
        payload["todo"] = todo.build(payload)
        text = report.render_markdown(payload)
        print(text)

        if report_dir:
            try:
                paths = report.write(report_dir, payload, keep_days=1)
                print(f"\n演示报告已写入：{paths['markdown']}")
            except OSError as exc:
                print(f"\n演示报告写入失败（不影响演示）：{exc}")
        return 0