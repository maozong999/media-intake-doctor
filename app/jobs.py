"""定时任务：把「体检」拆成可独立调度的几件事，并统一记录结果。

为什么拆：
- 完整体检要连 Emby、拉分集，重且慢，一天一次足够；
- strm 缺口、重复季目录这类纯本地扫描很轻，可以更频繁；
- 元数据新鲜度、CMS 核对依赖不同数据源，失败时不该拖累其他任务。

所有任务默认只读。唯一可能写的是 intake 的「刷新元数据」，且必须同时满足
dry_run=false、apply=true、web.allow_apply=true（网页触发时）三重条件。
"""
from __future__ import annotations

import json
import logging
import queue
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from . import clock, cron, report
from .checks import metadata as metadata_check
from .checks import season as season_check
from .checks import strm as strm_check
from .config import JOB_LABELS, JOB_NAMES, Config
from .sources.cms import Cms, CmsError
from .sources.emby import Emby, EmbyError

log = logging.getLogger("intake.jobs")


@dataclass
class JobResult:
    name: str
    ok: bool = True
    stamp: str = ""
    duration: float = 0.0
    summary: dict[str, Any] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    paths: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "ok": self.ok,
            "stamp": self.stamp,
            "epoch": clock.now().timestamp(),
            "duration": self.duration,
            "summary": self.summary,
            "errors": self.errors,
            "paths": self.paths,
        }


def _stamp() -> str:
    return clock.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------- 各任务实现

def _run_intake(cfg: Config, apply: bool) -> JobResult:
    from .runner import run_once

    result = run_once(cfg, apply=apply)
    payload = result.report or {}
    return JobResult(
        name="intake",
        ok=result.ok,
        stamp=str(payload.get("stamp") or _stamp()),
        duration=float(payload.get("duration_seconds") or 0),
        summary=payload.get("summary") or {},
        errors=list(result.errors),
        paths=result.paths,
    )


def _run_metadata(cfg: Config) -> JobResult:
    from .runner import Deadline

    started = time.monotonic()
    stamp = _stamp()
    errors: list[str] = []
    stats: dict[str, Any] = {"checked": 0, "refreshable": [], "source_missing": []}

    if not cfg.emby.enabled:
        errors.append("Emby 未启用，无法检查元数据新鲜度")
    else:
        emby = Emby(cfg.emby.url, cfg.emby.token,
                    timeout=cfg.limits.http_timeout_seconds,
                    retries=cfg.limits.http_retries)
        try:
            stats = metadata_check.check(
                emby, window_days=cfg.metadata_window_days,
                library_root=cfg.roots(),
                deadline=Deadline(cfg.limits.total_timeout_minutes),
                errors=errors,
            )
        except EmbyError as exc:
            errors.append(f"元数据检查失败：{exc}")

    payload = {
        "stamp": stamp,
        "version": report.VERSION,
        "kind": "metadata",
        "dry_run": True,
        "window_days": cfg.metadata_window_days,
        "checked": stats.get("checked", 0),
        "refreshable": stats.get("refreshable", []),
        "source_missing": stats.get("source_missing", []),
        "errors": errors,
    }
    lines = [f"# 元数据新鲜度 {stamp}", ""]
    lines.append(f"- 检查近 {cfg.metadata_window_days} 天入库 {payload['checked']} 条")
    lines.append(f"- 可刷新（nfo 有内容但 Emby 未生效）：{len(payload['refreshable'])}")
    lines.append(f"- 源数据缺失（nfo 本身没内容）：{len(payload['source_missing'])}")
    lines.append("")
    if errors:
        lines.append("## 本轮错误")
        lines.append("")
        for error in errors:
            lines.append(f"- {error}")
        lines.append("")
    for entry in payload["refreshable"][:50]:
        lines.append(f"- 可刷新：{entry.get('name')}（{', '.join(entry.get('problems') or [])}）")
    if payload["refreshable"]:
        lines.append("")
    lines.append("> 本任务只读，不会触发刷新；如需刷新请用 --apply 跑完整体检。")
    lines.append("")

    paths = report.write_kind(cfg.report_dir, "metadata", payload, "\n".join(lines),
                              keep_days=cfg.report_keep_days)
    return JobResult(name="metadata", ok=not errors, stamp=stamp,
                     duration=round(time.monotonic() - started, 1),
                     summary={"checked": payload["checked"],
                              "refreshable": len(payload["refreshable"]),
                              "source_missing": len(payload["source_missing"])},
                     errors=errors, paths=paths)


def _run_cms(cfg: Config) -> JobResult:
    started = time.monotonic()
    stamp = _stamp()
    errors: list[str] = []
    records = 0
    orphans: list[dict[str, Any]] = []

    if not cfg.cms.enabled:
        errors.append("CMS 未启用（cms.enabled=false）")
    else:
        try:
            cms = Cms(cfg.cms.sqlite_path, table=cfg.cms.table, window_days=cfg.cms.window_days)
            rows = cms.recent()
            records = len(rows)
            roots = [root.rstrip("/") for root in cfg.roots()]
            for row in rows:
                path = str(row.get("path") or "").strip()
                if not path:
                    continue
                if not any(path == root or path.startswith(root + "/") for root in roots):
                    continue
                if not Path(path).exists():
                    orphans.append({
                        "path": path,
                        "pick_code": str(row.get("pick_code") or ""),
                        "updated": str(row.get("updated") or ""),
                    })
        except CmsError as exc:
            errors.append(f"CMS 核对失败：{exc}")

    payload = {
        "stamp": stamp,
        "version": report.VERSION,
        "kind": "cms",
        "dry_run": True,
        "window_days": cfg.cms.window_days,
        "records": records,
        "orphans": len(orphans),
        "orphan_list": orphans[:100],
        "errors": errors,
    }
    lines = [f"# CMS 只读核对 {stamp}", ""]
    lines.append(f"- 窗口：近 {cfg.cms.window_days} 天")
    lines.append(f"- 记录 {records} 条，孤儿（有记录但本地文件不存在）{len(orphans)} 条")
    lines.append("")
    if errors:
        lines.append("## 本轮错误")
        lines.append("")
        for error in errors:
            lines.append(f"- {error}")
        lines.append("")
    if orphans:
        lines.append("## 孤儿记录")
        lines.append("")
        lines.append("| 路径 | pick_code | 更新时间 |")
        lines.append("| --- | --- | --- |")
        for entry in orphans[:100]:
            lines.append(f"| {entry['path']} | {entry['pick_code'] or '-'} | {entry['updated'] or '-'} |")
        lines.append("")
    lines.append("> 本任务只读，不会修改 CMS 数据库。")
    lines.append("")

    paths = report.write_kind(cfg.report_dir, "cms", payload, "\n".join(lines),
                              keep_days=cfg.report_keep_days)
    return JobResult(name="cms", ok=not errors, stamp=stamp,
                     duration=round(time.monotonic() - started, 1),
                     summary={"records": records, "orphans": len(orphans)},
                     errors=errors, paths=paths)


def _run_strm_gap(cfg: Config) -> JobResult:
    started = time.monotonic()
    stamp = _stamp()
    stats = strm_check.check(cfg)
    payload = {
        "stamp": stamp,
        "version": report.VERSION,
        "kind": "strm_gap",
        "dry_run": True,
        **stats,
    }
    paths = report.write_kind(cfg.report_dir, "strm_gap", payload, strm_check.render(payload),
                              keep_days=cfg.report_keep_days)
    return JobResult(name="strm_gap", ok=not stats.get("errors"), stamp=stamp,
                     duration=round(time.monotonic() - started, 1),
                     summary={"records": stats.get("records", 0),
                              "items": stats.get("items", 0),
                              "gaps": stats.get("gap_count", 0)},
                     errors=list(stats.get("errors") or []), paths=paths)


def _run_season_dup(cfg: Config) -> JobResult:
    started = time.monotonic()
    stamp = _stamp()
    stats = season_check.check(cfg)
    payload = {
        "stamp": stamp,
        "version": report.VERSION,
        "kind": "season_dup",
        "dry_run": True,
        **stats,
    }
    paths = report.write_kind(cfg.report_dir, "season_dup", payload,
                              season_check.render(payload), keep_days=cfg.report_keep_days)
    return JobResult(name="season_dup", ok=not stats.get("errors"), stamp=stamp,
                     duration=round(time.monotonic() - started, 1),
                     summary={"scanned_shows": stats.get("scanned_shows", 0),
                              "duplicates": stats.get("duplicate_count", 0)},
                     errors=list(stats.get("errors") or []), paths=paths)


def run_job(cfg: Config, name: str, *, apply: bool = False) -> JobResult:
    """同步执行一个任务。名字非法直接抛 ValueError，不做静默兜底。"""
    if name not in JOB_NAMES:
        raise ValueError(f"未知任务：{name}")
    if name == "intake":
        return _run_intake(cfg, apply)
    if name == "metadata":
        return _run_metadata(cfg)
    if name == "cms":
        return _run_cms(cfg)
    if name == "strm_gap":
        return _run_strm_gap(cfg)
    return _run_season_dup(cfg)


# ---------------------------------------------------------------- 调度器

class Scheduler:
    """单工作线程 + 单调度线程。

    同一时刻只跑一个任务：这些任务都会打 Emby / 读大目录，并发只会互相拖慢，
    还会让「谁把 Emby 打满了」变得难以排查。
    """

    def __init__(self, cfg: Config, *, apply: bool = False, state_path: str | None = None):
        self.cfg = cfg
        self.apply = apply
        self.state_path = state_path or f"{cfg.state_dir}/jobs.json"
        self._queue: "queue.Queue[tuple[str, bool]]" = queue.Queue()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._running: str | None = None
        self._pending: set[str] = set()
        self._next: dict[str, float] = {}
        self._last: dict[str, dict[str, Any]] = self._load()
        self._threads: list[threading.Thread] = []

    # ---------- 状态持久化 ----------

    def _load(self) -> dict[str, dict[str, Any]]:
        path = Path(self.state_path)
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        jobs = data.get("jobs") if isinstance(data, dict) else None
        return jobs if isinstance(jobs, dict) else {}

    def _save(self) -> None:
        path = Path(self.state_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"jobs": self._last, "updated": _stamp()}
        tmp = path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(path)
        except OSError:
            log.warning("任务状态写入失败：%s", path)

    # ---------- 生命周期 ----------

    def start(self) -> None:
        for job in self.cfg.jobs:
            if not job.enabled:
                continue
            try:
                schedule = cron.parse(job.schedule)
            except cron.CronError:
                continue
            last = self._last.get(job.name) or {}
            if job.name == "intake" and not last:
                # 常驻启动先跑一轮体检，和 0.2.x 行为一致
                self._next[job.name] = time.time()
            elif last.get("stamp"):
                try:
                    last_at = datetime.strptime(str(last["stamp"]), "%Y-%m-%d %H:%M:%S")
                    self._next[job.name] = schedule.next_run(last_at).timestamp()
                except (ValueError, TypeError):
                    self._next[job.name] = schedule.next_run(clock.now()).timestamp()
            else:
                self._next[job.name] = schedule.next_run(clock.now()).timestamp()

        worker = threading.Thread(target=self._work, name="job-worker", daemon=True)
        loop = threading.Thread(target=self._loop, name="job-scheduler", daemon=True)
        self._threads = [worker, loop]
        for thread in self._threads:
            thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        for thread in self._threads:
            thread.join(timeout=timeout)

    # ---------- 提交 ----------

    def submit(self, name: str, *, apply: bool = False) -> tuple[bool, str]:
        if name not in JOB_NAMES:
            return False, f"未知任务：{name}"
        with self._lock:
            if self._running == name:
                return False, "该任务正在运行"
            if name in self._pending:
                return False, "该任务已在队列中"
            self._pending.add(name)
        self._queue.put((name, apply))
        return True, "已加入队列"

    def _work(self) -> None:
        while not self._stop.is_set():
            try:
                name, apply = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            with self._lock:
                self._pending.discard(name)
                self._running = name
            try:
                result = run_job(self.cfg, name, apply=apply)
                self._last[name] = result.to_dict()
                self._save()
                log.info("任务 %s 完成：ok=%s 报告=%s", name, result.ok,
                         result.paths.get("markdown", ""))
            except Exception as exc:  # noqa: BLE001 - 单任务异常不能拖垮调度
                log.exception("任务 %s 异常", name)
                self._last[name] = {
                    "name": name, "ok": False, "stamp": _stamp(), "duration": 0,
                    "summary": {}, "errors": [f"{exc.__class__.__name__}: {exc}"], "paths": {},
                }
                self._save()
            finally:
                with self._lock:
                    self._running = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            now = time.time()
            for job in self.cfg.jobs:
                if not job.enabled:
                    continue
                due = self._next.get(job.name)
                if due is None or now < due:
                    continue
                try:
                    schedule = cron.parse(job.schedule)
                except cron.CronError:
                    continue
                self._next[job.name] = schedule.next_run(clock.now()).timestamp()
                ok, message = self.submit(job.name)
                if not ok:
                    log.info("任务 %s 跳过：%s", job.name, message)
            self._stop.wait(10.0)

    # ---------- 查询 ----------

    def status(self) -> dict[str, Any]:
        jobs = []
        for job in self.cfg.jobs:
            try:
                describe = cron.parse(job.schedule).describe()
            except cron.CronError:
                describe = job.schedule
            due = self._next.get(job.name)
            jobs.append({
                "name": job.name,
                "label": JOB_LABELS.get(job.name, job.name),
                "schedule": job.schedule,
                "describe": describe,
                "enabled": job.enabled,
                "next_run": clock.from_timestamp(due).strftime("%Y-%m-%d %H:%M:%S") if due else "-",
                "last": self._last.get(job.name) or {},
            })
        with self._lock:
            running = self._running
            pending = sorted(self._pending)
        return {"running": running, "pending": pending, "jobs": jobs}