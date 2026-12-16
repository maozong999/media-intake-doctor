"""核心逻辑单元测试：不联网、不依赖真实媒体库。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import clock, cron, diff, http, report  # noqa: E402
from app.checks import intake, metadata, retry  # noqa: E402
from app.state import Budget, Snapshot, last_run, mark_run  # noqa: E402


class CronTest(unittest.TestCase):
    def test_daily(self):
        schedule = cron.parse("10 7 * * *")
        self.assertEqual(schedule.describe(), "每天 07:10")
        self.assertEqual(schedule.interval_seconds(), 86400)
        now = datetime(2026, 12, 16, 6, 0)
        self.assertEqual(schedule.next_run(now), datetime(2026, 12, 16, 7, 10))
        later = datetime(2026, 12, 16, 8, 0)
        self.assertEqual(schedule.next_run(later), datetime(2026, 12, 17, 7, 10))

    def test_every_minutes(self):
        schedule = cron.parse("*/30 * * * *")
        self.assertEqual(schedule.interval_seconds(), 1800)
        now = datetime(2026, 12, 16, 10, 5)
        self.assertEqual(schedule.next_run(now), datetime(2026, 12, 16, 10, 30))

    def test_every_hours(self):
        schedule = cron.parse("15 */6 * * *")
        self.assertEqual(schedule.interval_seconds(), 21600)
        now = datetime(2026, 12, 16, 7, 0)
        self.assertEqual(schedule.next_run(now), datetime(2026, 12, 16, 12, 15))

    def test_reject_unsupported(self):
        for expr in ("0 8 * * 1", "0 8 1 * *", "*/5 8 * * *", "bad"):
            with self.assertRaises(cron.CronError):
                cron.parse(expr)


class IntakeParseTest(unittest.TestCase):
    def test_episode(self):
        self.assertEqual(intake.parse_episode("Show.S01E02.1080p.mkv"), (1, 2))
        self.assertEqual(intake.parse_episode("Show.第3集.mkv"), (1, 3))
        self.assertIsNone(intake.parse_episode("Show.2023.1080p.mkv"))

    def test_range(self):
        self.assertEqual(intake.parse_episode_range("Show.S01E02E03.mkv"),
                         [(1, 2), (1, 3)])
        self.assertEqual(intake.parse_episode_range("Show.S02E05.mkv"), [(2, 5)])

    def test_under_boundary(self):
        self.assertTrue(intake.under("/media/tv/a", "/media"))
        self.assertFalse(intake.under("/media2/tv/a", "/media"))
        self.assertTrue(intake.under("/media", "/media"))


class IntakeFlowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "media"
        self.root.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def _record(self, dest, media_type="tv", seasons="", episodes="", status=1):
        return {
            "id": "1", "title": "测试剧", "year": "2026", "type": media_type,
            "dest": dest, "status": status, "seasons": seasons, "episodes": episodes,
            "date": clock.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

    def test_movie_not_treated_as_tv(self):
        folder = self.root / "电影"
        folder.mkdir()
        (folder / "Movie.2026.mkv").write_text("x")
        items = intake.build_items(
            [self._record(str(folder / "Movie.2026.mkv"), media_type="movie")],
            library_root=str(self.root), window_days=2)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].media_type, "movie")
        intake.scan_local(items[0])
        self.assertEqual(items[0].status, "ok")

    def test_missing_strm(self):
        folder = self.root / "剧" / "Season 1"
        folder.mkdir(parents=True)
        (folder / "S01E01.mkv").write_text("x")
        items = intake.build_items(
            [self._record(str(self.root / "剧"), seasons="Season 1", episodes="1,2")],
            library_root=str(self.root), window_days=2)
        intake.scan_local(items[0])
        self.assertEqual(items[0].status, "missing_strm")
        self.assertEqual(items[0].missing_local, {(1, 2)})

    def test_dir_missing(self):
        items = intake.build_items(
            [self._record(str(self.root / "不存在"), seasons="Season 1", episodes="1")],
            library_root=str(self.root), window_days=2)
        intake.scan_local(items[0])
        self.assertEqual(items[0].status, "dir_missing")

    def test_emby_skipped_not_green(self):
        folder = self.root / "剧"
        folder.mkdir()
        (folder / "S01E01.mkv").write_text("x")
        items = intake.build_items(
            [self._record(str(folder), seasons="Season 1", episodes="1")],
            library_root=str(self.root), window_days=2)
        intake.scan_local(items[0])
        intake.mark_emby_skipped(items, "Emby 未启用")
        self.assertEqual(items[0].status, "emby_skipped")
        self.assertEqual(intake.summarize(items)["emby_skipped"], 1)

    def test_attach_series_and_episodes(self):
        folder = self.root / "剧"
        folder.mkdir()
        (folder / "S01E01.mkv").write_text("x")
        (folder / "S01E02.mkv").write_text("x")
        items = intake.build_items(
            [self._record(str(folder), seasons="Season 1", episodes="1,2")],
            library_root=str(self.root), window_days=2)
        intake.scan_local(items[0])
        need = intake.attach_series(items, [{"Id": "s1", "Name": "测试剧", "Path": str(folder)}])
        self.assertEqual(need, ["s1"])
        intake.attach_episodes(items, {"s1": [{"ParentIndexNumber": 1, "IndexNumber": 1}]})
        self.assertEqual(items[0].status, "missing_emby")
        self.assertEqual(items[0].missing_emby, {(1, 2)})


class MultiRootTest(unittest.TestCase):
    def test_out_of_scope_counted(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root_a = Path(tmp.name) / "media"
        root_b = Path(tmp.name) / "media2"
        (root_a / "剧A").mkdir(parents=True)
        (root_b / "剧B").mkdir(parents=True)
        (root_a / "剧A" / "S01E01.mkv").write_text("x")
        (root_b / "剧B" / "S01E01.mkv").write_text("x")
        now = clock.now().strftime("%Y-%m-%d %H:%M:%S")
        records = [
            {"id": "1", "title": "剧A", "type": "tv", "dest": str(root_a / "剧A"),
             "status": 1, "date": now, "seasons": "Season 1", "episodes": "1"},
            {"id": "2", "title": "剧B", "type": "tv", "dest": str(root_b / "剧B"),
             "status": 1, "date": now, "seasons": "Season 1", "episodes": "1"},
            {"id": "3", "title": "外部", "type": "tv", "dest": "/other/剧C",
             "status": 1, "date": now, "seasons": "Season 1", "episodes": "1"},
        ]
        stats = {}
        items = intake.build_items(records, library_root=[str(root_a), str(root_b)],
                                   window_days=2, stats=stats)
        self.assertEqual(len(items), 2)
        self.assertEqual(stats["out_of_scope"], 1)

    def test_single_root_still_works(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / "media"
        (root / "剧").mkdir(parents=True)
        now = clock.now().strftime("%Y-%m-%d %H:%M:%S")
        items = intake.build_items(
            [{"id": "1", "title": "剧", "type": "tv", "dest": str(root / "剧"),
              "status": 1, "date": now, "seasons": "Season 1", "episodes": "1"}],
            library_root=str(root), window_days=2)
        self.assertEqual(len(items), 1)


class ClockTest(unittest.TestCase):
    def test_offset_label(self):
        self.assertRegex(clock.offset_label(), r"^UTC[+-]\d{2}:\d{2}$")

    def test_to_local(self):
        from datetime import timezone
        value = datetime(2026, 12, 16, 0, 0, tzinfo=timezone.utc)
        local = clock.to_local(value)
        self.assertEqual(local, value.replace(tzinfo=None) + clock.OFFSET)


class MoviePilotTimeTest(unittest.TestCase):
    def test_record_time_formats(self):
        from app.sources.moviepilot import _record_time
        self.assertIsNotNone(_record_time({"date": "2026-12-16 07:10:00"}))
        self.assertIsNotNone(_record_time({"date": "2026-12-16T07:10:00Z"}))
        self.assertIsNotNone(_record_time({"create_time": "2026-12-16"}))
        self.assertIsNone(_record_time({"date": "not-a-date"}))
        self.assertIsNone(_record_time({}))


class ConfigTest(unittest.TestCase):
    def _write(self, text):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "config.toml"
        path.write_text(text, encoding="utf-8")
        return str(path)

    def test_emby_workers_range(self):
        from app import config as config_mod
        path = self._write(
            'library_root = "/tmp"\n[limits]\nemby_workers = 99\n'
            '[moviepilot]\nenabled = false\n[emby]\nenabled = false\n'
        )
        with self.assertRaises(config_mod.ConfigError):
            config_mod.load(path)

    def test_library_roots_override(self):
        from app import config as config_mod
        path = self._write(
            'library_root = "/tmp"\nlibrary_roots = ["/tmp", "/var"]\n'
            '[moviepilot]\nenabled = false\n[emby]\nenabled = false\n'
        )
        cfg = config_mod.load(path)
        self.assertEqual(cfg.roots(), ["/tmp", "/var"])


class DemoTest(unittest.TestCase):
    def test_demo_runs(self):
        from app import demo
        self.assertEqual(demo.run(), 0)


class RetryTest(unittest.TestCase):
    def test_categories(self):
        cases = {
            "目标文件已存在，跳过整理": "skip",
            "源文件不存在": "permanent",
            "Connection timeout": "transient",
            "未知错误": "unknown",
        }
        for message, expected in cases.items():
            failure = retry.classify_one({"errmsg": message, "title": "t"})
            self.assertEqual(failure.category, expected, message)

    def test_skip_not_actionable(self):
        failures = retry.classify([
            {"status": 0, "errmsg": "目标文件已存在，跳过整理"},
            {"status": 0, "errmsg": "源文件不存在"},
            {"status": 1, "errmsg": ""},
        ])
        counts = retry.summarize(failures)
        self.assertEqual(counts["skip"], 1)
        self.assertEqual(counts["actionable"], 1)


class StateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_budget(self):
        budget = Budget(os.path.join(self.dir, "budget.json"), per_day=1, total=2)
        self.assertTrue(budget.allowed("a"))
        budget.consume("a")
        self.assertFalse(budget.allowed("a"))
        budget.save()
        reloaded = Budget(os.path.join(self.dir, "budget.json"), per_day=1, total=2)
        self.assertFalse(reloaded.allowed("a"))
        self.assertFalse(reloaded.exhausted("a"))

    def test_prune(self):
        budget = Budget(os.path.join(self.dir, "budget.json"))
        budget.consume("a")
        budget.consume("b")
        budget.prune({"a"})
        self.assertIn("a", budget.data["retry"])
        self.assertNotIn("b", budget.data["retry"])

    def test_snapshot_and_run(self):
        snapshot = Snapshot(os.path.join(self.dir, "snapshot.json"))
        self.assertIsNone(snapshot.status_of("k"))
        snapshot.save({"k": "missing_strm"}, "2026-12-16 07:10:00")
        again = Snapshot(os.path.join(self.dir, "snapshot.json"))
        self.assertEqual(again.status_of("k"), "missing_strm")

        mark_run(self.dir, ok=True, stamp="2026-12-16 07:10:00")
        info = last_run(self.dir)
        self.assertTrue(info["ok"])
        self.assertGreater(info["epoch"], 0)


class DiffTest(unittest.TestCase):
    def test_new_and_recovered(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        snapshot = Snapshot(os.path.join(tmp.name, "snapshot.json"))
        item = intake.IntakeItem(key="/media/a", title="A", status="missing_strm")
        first = diff.compare([item], snapshot)
        self.assertFalse(first["has_baseline"])
        self.assertEqual(first["new_count"], 1)

        snapshot.save({"a": "missing_strm"}, "t")
        snapshot2 = Snapshot(os.path.join(tmp.name, "snapshot.json"))
        item.key = "a"
        item.status = "ok"
        second = diff.compare([item], snapshot2)
        self.assertTrue(second["has_baseline"])
        self.assertEqual(second["recovered_count"], 1)


class HttpTest(unittest.TestCase):
    def test_safe_url(self):
        masked = http.safe_url("https://sctapi.ftqq.com/SCT123456abcdef.send?k=1")
        self.assertNotIn("SCT123456abcdef", masked)
        self.assertNotIn("k=1", masked)

    def test_scheme(self):
        with self.assertRaises(http.HttpError):
            http.request("file:///etc/passwd", retries=0)


class MetadataTest(unittest.TestCase):
    def test_nfo_content(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "tvshow.nfo"
        path.write_text("<tvshow><plot>简介</plot><title>标题</title>"
                        "<uniqueid>123</uniqueid></tvshow>", encoding="utf-8")
        content = metadata._nfo_content(path)
        self.assertEqual(content["plot"], "简介")
        self.assertEqual(content["uniqueids"], ["123"])

    def test_problems(self):
        self.assertEqual(metadata._problems({"Overview": "x", "ImageTags": {"Primary": "1"},
                                             "ProviderIds": {"Tmdb": "1"},
                                             "MediaSources": [{}]}), [])
        self.assertIn("无简介", metadata._problems({}))


class ReportTest(unittest.TestCase):
    def test_render_and_write(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        payload = {
            "stamp": "2026-12-16 07:10:00", "version": report.VERSION, "dry_run": True,
            "summary": {"total": 1, "ok": 0, "tv": 1, "movie": 0, "missing_strm": 1},
            "items": [{"key": "/media/a", "title": "A", "media_type": "tv",
                       "status": "missing_strm", "missing_local": ["S01E02"], "detail": "本地缺 1 集"}],
            "failures": [], "metadata": {}, "cms": {"enabled": False},
            "changes": {"has_baseline": False}, "refreshed": [], "errors": [],
            "config": "dry_run=True",
        }
        text = report.render_markdown(payload)
        self.assertIn("媒体入库体检报告", text)
        self.assertIn("入库异常", text)
        paths = report.write(tmp.name, payload, keep_days=30)
        self.assertTrue(Path(paths["json"]).is_file())
        self.assertTrue(Path(paths["latest_md"]).is_file())


if __name__ == "__main__":
    unittest.main()
