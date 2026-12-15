"""单元测试：不联网、不依赖真实媒体库。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.checks import intake as I  # noqa: E402
from app.main import next_run, parse_cron  # noqa: E402


class TestParse(unittest.TestCase):
    def test_multi_episode(self):
        self.assertEqual(I.parse_episode_range("Show.S01E02E03.1080p.mkv"), [(1, 2), (1, 3)])

    def test_range(self):
        self.assertEqual(I.parse_episode_range("Show.S01E02-E04.mkv"), [(1, 2), (1, 3), (1, 4)])

    def test_chinese(self):
        self.assertEqual(I.parse_episode_range("某剧.第05集.mkv"), [(1, 5)])

    def test_x_format(self):
        self.assertEqual(I.parse_episode_range("Show.2x07.mkv"), [(2, 7)])

    def test_movie_has_no_episode(self):
        self.assertEqual(I.parse_episode_range("Movie.2024.2160p.mkv"), [])

    def test_mpl_fields(self):
        self.assertEqual(I.parse_mpl_fields({"seasons": "S01", "episodes": "E01,E02"}),
                         [(1, 1), (1, 2)])
        self.assertEqual(I.parse_mpl_fields({"seasons": "1", "episodes": "3"}), [(1, 3)])
        self.assertEqual(I.parse_mpl_fields({"episodes": ""}), [])


class TestPipeline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.season = os.path.join(self.root, "测试剧 (2024)", "Season 01")
        os.makedirs(self.season)
        for ep in (1, 2, 3):
            with open(os.path.join(self.season, f"测试剧 - S01E{ep:02d}.strm"), "w") as fh:
                fh.write("http://example")

    def tearDown(self):
        self.tmp.cleanup()

    def _items(self):
        records = [{
            "id": 1, "status": 1, "title": "测试剧", "year": "2024", "type": "tv",
            "seasons": "S01", "episodes": "E01,E02,E03,E04",
            "dest": os.path.join(self.season, "测试剧 - S01E01.strm"),
            "date": "2026-12-15 06:00:00",
        }]
        items = I.build_items(records, library_root=self.root, window_days=2)
        for item in items:
            I.scan_local(item)
        return items

    def test_missing_local_and_emby(self):
        items = self._items()
        series = [{"Id": "s1", "Name": "测试剧", "Path": os.path.join(self.root, "测试剧 (2024)")}]
        episodes = {"s1": [{"ParentIndexNumber": 1, "IndexNumber": 1},
                           {"ParentIndexNumber": 1, "IndexNumber": 2}]}
        I.match_emby(items, series, episodes)

        item = items[0]
        self.assertEqual(item.missing_local, {(1, 4)})
        self.assertEqual(item.missing_emby, {(1, 3), (1, 4)})
        self.assertEqual(item.status, "missing_strm")

        stats = I.summarize(items)
        self.assertEqual(stats["missing_strm"], 1)
        self.assertEqual(stats["missing_emby"], 1)
        self.assertEqual(stats["ok"], 0)

    def test_dir_missing_has_no_episode_gap(self):
        records = [{
            "id": 2, "status": 1, "title": "缺目录剧", "year": "2023", "type": "tv",
            "seasons": "S01", "episodes": "E01",
            "dest": os.path.join(self.root, "缺目录剧 (2023)", "Season 01", "x.S01E01.strm"),
            "date": "2026-12-15 06:10:00",
        }]
        items = I.build_items(records, library_root=self.root, window_days=2)
        for item in items:
            I.scan_local(item)
        self.assertEqual(items[0].status, "dir_missing")
        self.assertEqual(items[0].missing_local, set())
        self.assertEqual(items[0].missing_emby, set())


class TestSchedule(unittest.TestCase):
    def test_daily(self):
        self.assertEqual(parse_cron("10 7 * * *"), (10, 7))
        now = datetime(2026, 12, 15, 8, 0)
        self.assertEqual(next_run("10 7 * * *", now), datetime(2026, 12, 16, 7, 10))

    def test_interval(self):
        now = datetime(2026, 12, 15, 8, 7)
        self.assertEqual(next_run("*/30 * * * *", now), datetime(2026, 12, 15, 8, 30))

    def test_reject_unsupported(self):
        with self.assertRaises(ValueError):
            parse_cron("0 7 * * 1")


if __name__ == "__main__":
    unittest.main()