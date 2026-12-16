"""单轮体检编排。

顺序：取记录 → 聚合条目 → 扫本地 → 查 Emby → 查 CMS → 失败分类
→ 元数据检测 → 受控刷新 → 与上轮对比 → 通知 → 出报告 → 落状态。

四条硬约束：
1. 任何一步失败都不影响其余步骤，错误逐条收集进报告。
2. Emby 没比对成功时，条目必须显式标 emby_skipped，不能留假绿。
3. 写操作（刷新）只在 apply=True 且预算允许时执行，且必须 consume 预算。
4. 通知失败只记录、不改变本轮 ok：体检结论不能被推送通道拖成失败。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import threading
import time
from dataclasses import dataclass, field
from typing import Any

from . import clock, diff, notify, report, todo
from .checks import intake as intake_check
from .checks import metadata as metadata_check
from .checks import retry as retry_check
from .sources.cms import Cms, CmsError
from .sources.cms import check as cms_check
from .sources.emby import Emby, EmbyError
from .sources.moviepilot import MoviePilot, MoviePilotError
from .state import Budget, Snapshot, mark_run


class Deadline:
    """整轮超时。到点后不再发起新的网络请求，已拿到的数据照常出报告。"""

    def __init__(self, minutes: int):
        self.minutes = minutes
        self.end = time.monotonic() + max(1, minutes) * 60

    def expired(self) -> bool:
        return time.monotonic() >= self.end

    def remaining(self) -> float:
        return max(0.0, self.end - time.monotonic())


@dataclass
class RunResult:
    ok: bool = True
    report: dict[str, Any] = field(default_factory=dict)
    paths: dict[str, str] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


def _collect_emby(cfg, items, deadline: Deadline, errors: list[str]) -> bool:
    """查 Emby 并挂到条目上。返回是否完成比对。"""
    emby = Emby(cfg.emby.url, cfg.emby.token,
                timeout=cfg.limits.http_timeout_seconds,
                retries=cfg.limits.http_retries)
    try:
        busy = emby.busy_tasks()
    except EmbyError as exc:
        errors.append(f"Emby 任务状态查询失败：{exc}")
        busy = []
    # 扫描进行中直接跳过会得到「Emby 缺集」的假异常；先等一轮再重查
    waited = 0.0
    while busy and waited < 120 and not deadline.expired():
        time.sleep(15)
        waited += 15
        try:
            busy = emby.busy_tasks()
        except EmbyError:
            break
    if busy:
        intake_check.mark_emby_skipped(
            items, "Emby 正在扫描/刷新（已等待 %d 秒）：%s" % (int(waited), "、".join(busy[:3]))
        )
        return False

    try:
        series = emby.series()
        movies = emby.movies()
    except EmbyError as exc:
        errors.append(f"Emby 列表查询失败：{exc}")
        intake_check.mark_emby_skipped(items, "Emby 列表查询失败")
        return False

    need = intake_check.attach_series(items, series, movies)
    episodes: dict[str, list[dict[str, Any]]] = {}
    failed: set[str] = set()
    lock = threading.Lock()

    def fetch(series_id: str) -> None:
        if deadline.expired():
            with lock:
                errors.append("整轮超时，部分剧集未拉取分集")
                failed.add(series_id)
            return
        try:
            data = emby.episodes(series_id)
        except EmbyError as exc:
            with lock:
                errors.append(f"Emby 分集查询失败 {series_id}：{exc}")
                failed.add(series_id)
            return
        with lock:
            episodes[series_id] = data

    # 分集查询是纯读、彼此独立，用少量线程并发，避免几十部剧串行拖满整轮超时
    workers = max(1, min(cfg.limits.emby_workers, len(need) or 1))
    if workers == 1:
        for series_id in need:
            fetch(series_id)
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(fetch, need))

    intake_check.attach_episodes(items, episodes)
    for item in items:
        if item.emby_series_id and item.emby_series_id in failed:
            item.status = "emby_skipped"
            item.detail = "分集查询失败，本轮未比对"
    return True


def _apply_refresh(cfg, items, refreshable, budget: Budget,
                   deadline: Deadline, errors: list[str]) -> list[dict[str, Any]]:
    """受控刷新：只刷「Emby 缺集」的剧和「nfo 有内容但没生效」的条目。

    每刷一条都 consume 预算，避免同一部剧每轮都被刷、把 Emby 打满。
    """
    emby = Emby(cfg.emby.url, cfg.emby.token,
                timeout=cfg.limits.http_timeout_seconds,
                retries=cfg.limits.http_retries)
    done: list[dict[str, Any]] = []

    targets: list[tuple[str, str, bool]] = []
    for item in items:
        if item.status == "missing_emby" and item.emby_series_id:
            targets.append((item.emby_series_id, item.title or item.key, True))
    for entry in refreshable:
        item_id = str(entry.get("id") or "")
        if item_id:
            targets.append((item_id, str(entry.get("name") or item_id), False))

    seen: set[str] = set()
    for item_id, name, recursive in targets:
        if item_id in seen:
            continue
        if len(done) >= cfg.limits.refresh_series_per_run:
            errors.append(f"刷新预算用尽（{cfg.limits.refresh_series_per_run} 条/轮）")
            break
        if deadline.expired():
            errors.append("整轮超时，剩余刷新未执行")
            break
        if not budget.allowed(item_id):
            continue
        seen.add(item_id)
        status, ok = emby.refresh(item_id, recursive=recursive)
        budget.consume(item_id)
        done.append({"id": item_id, "name": name, "status": status, "ok": ok})
        if not ok:
            errors.append(f"刷新失败 {name}：HTTP {status}")
    return done


def run_once(cfg, *, apply: bool = False, verbose: bool = False,
             notify_enabled: bool = True) -> RunResult:
    from .config import ignored

    result = RunResult()
    errors = result.errors
    deadline = Deadline(cfg.limits.total_timeout_minutes)
    started = time.monotonic()
    stamp = clock.now().strftime("%Y-%m-%d %H:%M:%S")
    apply = bool(apply) and not cfg.dry_run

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
            records = mp.history(window_days=cfg.window_days)
        except MoviePilotError as exc:
            errors.append(f"MoviePilot 记录获取失败：{exc}")
        for note in getattr(mp, "notes", []):
            errors.append(f"MoviePilot 提示：{note}")
    else:
        errors.append("MoviePilot 未启用，无法核对入库")

    scope: dict[str, Any] = {}
    items = intake_check.build_items(records, library_root=cfg.roots(),
                                     window_days=cfg.window_days, stats=scope)
    items = [item for item in items if not ignored(cfg, key=item.key, title=item.title)]
    for item in items:
        intake_check.scan_local(item)

    # 路径映射校验：记录不少但一条都没落进媒体库根目录，几乎一定是配置错，
    # 这种情况必须报错，否则报告会显示「一切正常」
    if records and not items and scope.get("out_of_scope"):
        errors.append(
            f"路径映射可能配置错误：{scope['out_of_scope']} 条整理记录都不在媒体库根目录下"
            f"（当前根目录：{'、'.join(cfg.roots()) or '未配置'}）"
        )

    if cfg.emby.enabled:
        _collect_emby(cfg, items, deadline, errors)
    else:
        intake_check.mark_emby_skipped(items, "Emby 未启用")

    cms_stats: dict[str, Any] = {"enabled": False}
    if cfg.cms.enabled:
        try:
            cms = Cms(cfg.cms.sqlite_path, table=cfg.cms.table,
                      window_days=cfg.cms.window_days)
            cms_stats = cms_check(items, cms, library_root=cfg.roots())
            cms_stats["enabled"] = True
            for note in getattr(cms, "notes", []):
                errors.append(f"CMS 提示：{note}")
            if cfg.cms.strict and cms_stats.get("orphans", 0):
                errors.append(
                    f"CMS 孤儿记录 {cms_stats['orphans']} 条（strict 模式计入异常）"
                )
        except CmsError as exc:
            errors.append(f"CMS 核对失败：{exc}")
            cms_stats = {"enabled": True, "error": str(exc)}

    failures = retry_check.classify(records)
    failure_dicts = [failure.to_dict() for failure in failures]

    meta_stats: dict[str, Any] = {"checked": 0, "refreshable": [], "source_missing": []}
    if cfg.emby.enabled:
        emby = Emby(cfg.emby.url, cfg.emby.token,
                    timeout=cfg.limits.http_timeout_seconds,
                    retries=cfg.limits.http_retries)
        meta_stats = metadata_check.check(
            emby, window_days=cfg.metadata_window_days,
            library_root=cfg.roots(), deadline=deadline, errors=errors,
            check_episodes=cfg.metadata_check_episodes,
        )

    budget = Budget(f"{cfg.state_dir}/budget.json",
                    per_day=max(1, cfg.limits.refresh_per_day),
                    total=max(1, cfg.limits.retry_max_attempts))
    refreshed: list[dict[str, Any]] = []
    if apply:
        refreshed = _apply_refresh(cfg, items, meta_stats.get("refreshable", []),
                                   budget, deadline, errors)
        budget.prune({item.emby_series_id for item in items if item.emby_series_id})
        budget.save()

    snapshot = Snapshot(f"{cfg.state_dir}/snapshot.json")
    changes = diff.compare(items, snapshot)

    payload: dict[str, Any] = {
        "stamp": stamp,
        "duration_seconds": round(time.monotonic() - started, 1),
        "version": report.VERSION,
        "dry_run": not apply,
        "summary": {**intake_check.summarize(items), **scope},
        "items": [item.to_dict() for item in items],
        "failures": failure_dicts,
        "metadata": meta_stats,
        "cms": cms_stats,
        "changes": changes,
        "refreshed": refreshed,
        "errors": errors,
        "config": cfg.summary(),
    }
    payload["todo"] = todo.build(payload)

    # 先通知、后写报告：通知结果要能进报告，但通知失败不能改变体检结论
    notify_info: dict[str, Any] = {"attempted": False, "sent": False, "message": ""}
    if notify_enabled and notify.should_notify(cfg, payload):
        notify_info["attempted"] = True
        sent, message = notify.send(cfg, payload)
        notify_info["sent"] = bool(sent)
        notify_info["message"] = "" if sent else str(message)
    payload["notify"] = notify_info

    paths = report.write(cfg.report_dir, payload, keep_days=cfg.report_keep_days)
    paths["todo"] = report.write_todo(cfg.report_dir, payload["todo"])

    snapshot.save(diff.snapshot_items(items), stamp,
                  diff.snapshot_streaks(items, snapshot))
    mark_run(cfg.state_dir, ok=not errors, stamp=stamp)

    result.ok = not errors
    result.report = payload
    result.paths = paths
    return result