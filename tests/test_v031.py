"""0.3.1 新增逻辑测试：多根目录、版本链、分集下钻、连续轮次、审计日志。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import config as config_mod  # noqa: E402
from app import diff  # noqa: E402
from app.checks import intake, metadata  # noqa: E402
from app.sources import cms as cms_mod  # noqa: E402
from app.state import Snapshot  # noqa: E402
from app.web.app import WebApp  # noqa: E402
from app.web.auth import hash_password  # noqa: E402


class FakeItem:
    def __init__(self, key: str, status: str, title: str = ""):
        self.key = key
        self.status = status
        self.title = title or key
        self.media_type = "tv"
        self.detail = ""


class MultiRootTest(unittest.TestCase):
    def test_cms_check_accepts_iterable_roots(self):
        with tempfile.TemporaryDirectory() as base:
            tv1 = Path(base) / "tv1"
            tv2 = Path(base) / "tv2"
            tv1.mkdir()
            tv2.mkdir()
            (tv1 / "a.mkv").write_bytes(b"x")
            (tv2 / "b.mkv").write_bytes(b"x")

            class FakeCms:
                def __init__(self):
                    self.notes = []

                def recent(self, window_days=7):
                    return [
                        {"path": str(tv1 / "a.mkv"), "pick_code": "p1", "updated": ""},
                        {"path": str(tv2 / "b.mkv"), "pick_code": "p2", "updated": ""},
                        {"path": str(tv2 / "gone.mkv"), "pick_code": "p3", "updated": ""},
                        {"path": "/other/c.mkv", "pick_code": "p4", "updated": ""},
                    ]

            item_a = intake.IntakeItem(key="a", title="a", media_type="tv", dest_dir=str(tv1))
            item_b = intake.IntakeItem(key="b", title="b", media_type="tv", dest_dir=str(tv2))
            stats = cms_mod.check([item_a, item_b], FakeCms(),
                                  library_root=[str(tv1), str(tv2)])
            self.assertTrue(item_a.cms_seen)
            self.assertTrue(item_b.cms_seen)
            # 只有 tv2/gone.mkv 是根内孤儿；/other 不在根内，不计
            self.assertEqual(stats["orphans"], 1)

    def test_build_items_multi_roots(self):
        records = [
            {"dest": "/tv1/Show/Season 1/Show.S01E01.mkv", "status": 1, "date": "2026-12-16 10:00:00"},
            {"dest": "/tv2/Movie/Movie.2026.mkv", "status": 1, "date": "2026-12-16 10:00:00"},
            {"dest": "/elsewhere/X.mkv", "status": 1, "date": "2026-12-16 10:00:00"},
        ]
        stats: dict = {}
        items = intake.build_items(records, library_root=["/tv1", "/tv2"],
                                   window_days=7, stats=stats)
        self.assertEqual(len(items), 2)
        self.assertEqual(stats.get("out_of_scope"), 1)


class StaleVersionTest(unittest.TestCase):
    def test_same_episode_keeps_latest_and_records_stale(self):
        records = [
            {"dest": "/tv/Show/Season 1/Show.S01E01.1080p.mkv", "status": 1,
             "date": "2026-12-15 10:00:00"},
            {"dest": "/tv/Show/Season 1/Show.S01E01.2160p.mkv", "status": 1,
             "date": "2026-12-16 10:00:00"},
        ]
        items = intake.build_items(records, library_root="/tv", window_days=7)
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertIn("2160p", item.dest_file)
        self.assertTrue(item.stale_versions)
        self.assertIn("1080p", item.stale_versions[0])

    def test_status_string_success(self):
        records = [{"dest": "/tv/Show/Season 1/Show.S01E01.mkv", "status": "success",
                    "date": "2026-12-16 10:00:00"}]
        items = intake.build_items(records, library_root="/tv", window_days=7)
        self.assertEqual(len(items), 1)


class FakeEmby:
    def __init__(self, episodes, series=None, movies=None):
        self._episodes = episodes
        self._series = series or []
        self._movies = movies or []

    def series(self):
        return self._series

    def movies(self):
        return self._movies

    def episodes(self, series_id):
        return self._episodes


class EpisodeDrilldownTest(unittest.TestCase):
    def test_episode_placeholder_detected(self):
        with tempfile.TemporaryDirectory() as base:
            lib = Path(base) / "tv"
            season = lib / "Show" / "Season 1"
            season.mkdir(parents=True)
            video = season / "Show.S01E01.mkv"
            video.write_bytes(b"x")
            (season / "Show.S01E01.nfo").write_text(
                "<episodedetails><title>第 1 集</title><plot /></episodedetails>",
                encoding="utf-8")

            series = [{"Id": "s1", "Name": "Show", "Type": "Series",
                       "Path": str(lib / "Show"), "DateCreated": "2026-12-16T00:00:00Z"}]
            emby = FakeEmby([{
                "Id": "e1", "Name": "第1集", "IndexNumber": 1, "ParentIndexNumber": 1,
                "Overview": "", "ImageTags": {}, "Path": str(video),
            }], series=series)
            stats = metadata.check(
                emby, window_days=7, library_root=str(lib), check_episodes=True,
            )
            self.assertEqual(stats["episodes_checked"], 1)
            self.assertEqual(stats["episode_source_missing"], 1)
            self.assertEqual(stats["episode_refreshable"], 0)

    def test_episode_nfo_has_content_marks_refreshable(self):
        with tempfile.TemporaryDirectory() as base:
            lib = Path(base) / "tv"
            season = lib / "Show" / "Season 1"
            season.mkdir(parents=True)
            video = season / "Show.S01E02.mkv"
            video.write_bytes(b"x")
            (season / "Show.S01E02.nfo").write_text(
                "<episodedetails><title>真实标题</title><plot>真实简介</plot></episodedetails>",
                encoding="utf-8")

            series = [{"Id": "s1", "Name": "Show", "Type": "Series",
                       "Path": str(lib / "Show"), "DateCreated": "2026-12-16T00:00:00Z"}]
            emby = FakeEmby([{
                "Id": "e2", "Name": "第2集", "IndexNumber": 2, "ParentIndexNumber": 1,
                "Overview": "", "ImageTags": {}, "Path": str(video),
            }], series=series)
            stats = metadata.check(
                emby, window_days=7, library_root=str(lib), check_episodes=True,
            )
            self.assertEqual(stats["episode_refreshable"], 1)
            self.assertEqual(stats["refreshable"][0]["type"], "episode")


class StreakTest(unittest.TestCase):
    def test_streak_accumulates(self):
        with tempfile.TemporaryDirectory() as base:
            path = os.path.join(base, "snap.json")
            Path(path).write_text(json.dumps({
                "stamp": "2026-12-15 07:10:00",
                "items": {"k": "missing_strm"},
                "streaks": {"k": 2},
            }), encoding="utf-8")
            snapshot = Snapshot(path)
            self.assertEqual(snapshot.streak_of("k"), 2)

            items = [FakeItem("k", "missing_strm", "Show")]
            changes = diff.compare(items, snapshot)
            self.assertEqual(changes["persistent_count"], 1)
            self.assertEqual(changes["persistent"][0]["streak"], 3)
            self.assertEqual(changes["long_persistent_count"], 1)

            streaks = diff.snapshot_streaks(items, snapshot)
            self.assertEqual(streaks["k"], 3)

    def test_recovered_resets_streak(self):
        with tempfile.TemporaryDirectory() as base:
            path = os.path.join(base, "snap.json")
            Path(path).write_text(json.dumps({
                "stamp": "x", "items": {"k": "missing_strm"}, "streaks": {"k": 5},
            }), encoding="utf-8")
            snapshot = Snapshot(path)
            items = [FakeItem("k", "ok", "Show")]
            changes = diff.compare(items, snapshot)
            self.assertEqual(changes["recovered_count"], 1)
            self.assertEqual(diff.snapshot_streaks(items, snapshot), {})


class AuditTest(unittest.TestCase):
    def test_audit_written_without_secret(self):
        with tempfile.TemporaryDirectory() as base:
            Path(base, "lib").mkdir()
            cfg_path = os.path.join(base, "config.toml")
            Path(cfg_path).write_text(f'''
library_roots = ["{base}/lib"]
state_dir = "{base}/state"
report_dir = "{base}/report"
log_dir = "{base}/log"
dry_run = true

[moviepilot]
enabled = false

[emby]
enabled = false

[web]
enabled = true
bind = "127.0.0.1"
port = 8080
password_hash = "{hash_password('testpass123')}"
''', encoding="utf-8")
            cfg = config_mod.load(cfg_path)
            app = WebApp(cfg, cfg_path, scheduler=None)
            app.audit("run_job", "intake apply=False", "10.0.0.9", True, "已提交")
            log_path = os.path.join(cfg.state_dir, "audit.log")
            self.assertTrue(os.path.isfile(log_path))
            text = Path(log_path).read_text(encoding="utf-8")
            record = json.loads(text.strip().splitlines()[-1])
            self.assertEqual(record["action"], "run_job")
            self.assertEqual(record["ip"], "10.0.0.9")
            self.assertNotIn("testpass123", text)
            self.assertEqual(os.stat(log_path).st_mode & 0o777, 0o600)


class ConfigValidateTest(unittest.TestCase):
    def _load(self, base: str, extra: str):
        Path(base, "lib").mkdir(exist_ok=True)
        path = os.path.join(base, "config.toml")
        Path(path).write_text(f'''
library_roots = ["{base}/lib"]
state_dir = "{base}/state"
report_dir = "{base}/report"
log_dir = "{base}/log"

[moviepilot]
enabled = false
sqlite_path = "{base}/user.db"

[emby]
enabled = false
url = "http://emby:8096"
token = "dummy"
{extra}
''', encoding="utf-8")
        return config_mod.load(path)

    def test_refresh_per_day_zero_rejected(self):
        with tempfile.TemporaryDirectory() as base:
            with self.assertRaises(config_mod.ConfigError):
                self._load(base, "[limits]\nrefresh_per_day = 0\n")

    def test_http_timeout_out_of_range(self):
        with tempfile.TemporaryDirectory() as base:
            with self.assertRaises(config_mod.ConfigError):
                self._load(base, "[limits]\nhttp_timeout_seconds = 999\n")

    def test_metadata_check_episodes_default_true(self):
        with tempfile.TemporaryDirectory() as base:
            cfg = self._load(base, "")
            self.assertTrue(cfg.metadata_check_episodes)


if __name__ == "__main__":
    unittest.main()