"""单次体检编排。

顺序：取基准 → 查本地 → 查 Emby → 分级处理 → 失败分类 → 元数据检测 → 出报告。
所有写操作都受 dry_run 与限额双重约束。
"""
from __future__ import annotations

import logging
import time
from datetime import datetime
from typing import Any

from . import clock
from . import report as report_mod
from .checks import intake as intake_mod
from .checks import metadata as metadata_mod
from .checks import retry as retry_mod
from .config import Config
from .notify import build as build_notifier
from .sources.emby import Emby, EmbyError
from .sources.moviepilot import MoviePilot, MoviePilotError
from .state import Budget


def run(cfg: Config, logger: logging.Logger) -> dict[str, Any]:
    started = time.time()
    now = clock.now()
    actions: list[str] = []
    errors: list[str] = []

    report: dict[str, Any] = {
        "meta": {
            "date": now.strftime("%Y-%m-%d %H:%M:%S"),
            "stamp": now.strftime("%Y%m%d-%H%M%S"),
            "dry_run": cfg.dry_run,
            "window_days": cfg.window_days,
            "metadata_window_days": cfg.metadata_window_days,
            "library_root": cfg.library_root,
        },
        "intake": {},
        "items": [],
        "metadata": {},
        "retry": {},
        "actions": actions,
        "errors": errors,
    }

    # ---------- 1. 取基准 ----------
    records: list[dict[str, Any]] = []
    if cfg.moviepilot.enabled:
        client = MoviePilot(
            cfg.moviepilot.url, cfg.moviepilot.token,
            sqlite_path=cfg.moviepilot.sqlite_path,
            page_size=cfg.moviepilot.page_size,
            max_pages=cfg.moviepilot.max_pages,
            timeout=cfg.limits.http_timeout_seconds,
            retries=cfg.limits.http_retries,
        )
        try:
            records = client.history(status=1)
            logger.info("MoviePilot 成功记录 %d 条", len(records))
        except MoviePilotError as exc:
            errors.append(f"MoviePilot 读取失败：{exc}")
            logger.error("MoviePilot 读取失败：%s", exc)
    else:
        logger.info("MoviePilot 未启用，跳过基准采集")

    items = intake_mod.build_items(
        records, library_root=cfg.library_root, window_days=cfg.window_days
    )
    logger.info("聚合出待核对条目 %d 个", len(items))

    # ---------- 2. 查本地 ----------
    for item in items:
        intake_mod.scan_local(item)

    # ---------- 3. 查 Emby ----------
    emby: Emby | None = None
    if cfg.emby.enabled:
        emby = Emby(cfg.emby.url, cfg.emby.token,
                    timeout=cfg.limits.http_timeout_seconds,
                    retries=cfg.limits.http_retries)
        try:
            busy = emby.busy_tasks()
            if busy:
                logger.warning("Emby 正在扫描（%s），本轮跳过 Emby 比对", ", ".join(busy))
                actions.append(f"Emby 扫描进行中，跳过比对：{', '.join(busy)}")
            else:
                series = emby.series()
                episodes_by_series: dict[str, list[dict[str, Any]]] = {}
                for entry in series:
                    series_id = str(entry.get("Id") or "")
                    if not series_id:
                        continue
                    try:
                        episodes_by_series[series_id] = emby.episodes(series_id)
                    except EmbyError as exc:
                        logger.warning("读取剧集分集失败 %s：%s", entry.get("Name"), exc)
                intake_mod.match_emby(items, series, episodes_by_series)
                logger.info("Emby 比对完成，剧集 %d 部", len(series))
        except EmbyError as exc:
            errors.append(f"Emby 查询失败：{exc}")
            logger.error("Emby 查询失败：%s", exc)

    report["intake"] = intake_mod.summarize(items)
    report["items"] = [item.to_dict() for item in items]

    # ---------- 4. 分级处理 ----------
    if emby is not None and not cfg.dry_run:
        refresh_budget = cfg.limits.refresh_series_per_run
        for item in items:
            if item.status != "missing_emby" or not item.emby_series_id:
                continue
            if refresh_budget <= 0:
                actions.append("刷新次数已达上限，剩余条目留待下轮")
                break
            try:
                status = emby.refresh(item.emby_series_id, recursive=False)
                refresh_budget -= 1
                actions.append(f"刷新 Emby 剧集：{item.title or item.key}（HTTP {status}）")
                logger.info("刷新 %s -> HTTP %s", item.title or item.key, status)
            except Exception as exc:  # noqa: BLE001 - 单条失败不影响整体
                errors.append(f"刷新失败 {item.title or item.key}：{exc}")
                logger.warning("刷新失败 %s：%s", item.title or item.key, exc)
    elif emby is not None and cfg.dry_run:
        pending = [item for item in items if item.status == "missing_emby" and item.emby_series_id]
        if pending:
            actions.append(f"DRY-RUN：本应刷新 {len(pending)} 部剧集，未执行")

    # ---------- 5. 失败记录分类 ----------
    failures: list[retry_mod.Failure] = []
    if cfg.moviepilot.enabled:
        try:
            client = MoviePilot(
                cfg.moviepilot.url, cfg.moviepilot.token,
                sqlite_path=cfg.moviepilot.sqlite_path,
                page_size=cfg.moviepilot.page_size,
                max_pages=cfg.moviepilot.max_pages,
                timeout=cfg.limits.http_timeout_seconds,
                retries=cfg.limits.http_retries,
            )
            raw_failures = client.history(status=0)
            # 防御：部分版本会忽略 status 参数，成功记录不能算失败
            raw_failures = [r for r in raw_failures if str(r.get("status")) != "1"]
            failures = retry_mod.classify_all(raw_failures)
        except MoviePilotError as exc:
            errors.append(f"失败记录读取失败：{exc}")
    report["retry"] = retry_mod.summarize(failures)
    report["failures"] = [failure.to_dict() for failure in failures]

    budget = Budget(f"{cfg.state_dir}/retry.json",
                    per_day=1, total=cfg.limits.retry_max_attempts)
    retryable = [f for f in failures if f.category == "transient" and budget.allowed(f.record_id)]
    if retryable and cfg.dry_run:
        actions.append(f"DRY-RUN：{len(retryable)} 条网络类失败可重试，未执行")
    elif retryable:
        actions.append(f"{len(retryable)} 条网络类失败待重试（需人工确认后开启）")
    budget.save()

    # ---------- 6. 元数据检测 ----------
    if emby is not None:
        try:
            candidates = emby.series() + emby.movies()
            issues = metadata_mod.check(candidates, window_days=cfg.metadata_window_days)
            report["metadata"] = metadata_mod.summarize(issues)

            refreshable = [issue for issue in issues if issue.kind == "nfo_ready"]
            if refreshable and cfg.dry_run:
                actions.append(f"DRY-RUN：{len(refreshable)} 条元数据可刷新，未执行")
            elif refreshable:
                limit = cfg.limits.refresh_series_per_run
                for issue in refreshable[:limit]:
                    try:
                        status = emby.refresh(issue.item_id, recursive=False)
                        actions.append(f"刷新元数据：{issue.name}（HTTP {status}）")
                    except Exception as exc:  # noqa: BLE001
                        errors.append(f"元数据刷新失败 {issue.name}：{exc}")
                if len(refreshable) > limit:
                    actions.append(f"元数据刷新达上限，剩余 {len(refreshable) - limit} 条下轮处理")
        except EmbyError as exc:
            errors.append(f"元数据检测失败：{exc}")
            logger.error("元数据检测失败：%s", exc)

    # ---------- 7. 出报告 ----------
    report["meta"]["elapsed_seconds"] = time.time() - started
    paths = report_mod.write(report, cfg.report_dir, keep_days=cfg.report_keep_days)
    report["paths"] = paths
    logger.info("报告已写入：%s", paths["markdown"])

    # ---------- 8. 通知 ----------
    notifier = build_notifier(cfg.notify)
    if notifier.enabled and _need_notify(report):
        title, body = _compose_message(report, cfg)
        ok, detail = notifier.send(title, body)
        logger.info("通知发送%s：%s", "成功" if ok else "失败", detail)
        actions.append(f"通知{'已发送' if ok else '发送失败'}：{detail}")

    return report


def _need_notify(report: dict[str, Any]) -> bool:
    """只有异常、自动修复或待人工处理时才推送；全绿不打扰。"""
    intake = report.get("intake", {})
    meta = report.get("metadata", {})
    retry = report.get("retry", {})
    abnormal = (
        intake.get("missing_strm", 0)
        + intake.get("missing_emby", 0)
        + intake.get("dir_missing", 0)
        + intake.get("local_unreadable", 0)
    )
    return bool(
        abnormal
        or meta.get("total", 0)
        or retry.get("transient", 0)
        or retry.get("permanent", 0)
        or report.get("errors")
    )


def _compose_message(report: dict[str, Any], cfg: Config) -> tuple[str, str]:
    intake = report.get("intake", {})
    meta = report.get("metadata", {})
    retry = report.get("retry", {})
    mode = "只读" if cfg.dry_run else "执行"

    title = f"入库体检 {report['meta']['date'][:10]}（{mode}）"
    lines = [
        f"待核对 {intake.get('total', 0)} 条，正常 {intake.get('ok', 0)} 条",
        f"本地缺 strm：{intake.get('missing_strm', 0)}",
        f"Emby 缺集：{intake.get('missing_emby', 0)}",
        f"目录异常：{intake.get('dir_missing', 0) + intake.get('local_unreadable', 0)}",
        f"元数据待刷新：{meta.get('nfo_ready', 0)}，源数据缺失：{meta.get('source_missing', 0)}",
        f"失败记录：可重试 {retry.get('transient', 0)}，不可重试 {retry.get('permanent', 0)}",
    ]

    abnormal = [item for item in report.get("items", []) if item.get("status") != "ok"]
    if abnormal:
        lines.append("")
        lines.append("异常条目：")
        for item in abnormal[: cfg.notify.max_items]:
            lines.append(f"- {item.get('title') or item.get('key')}：{item.get('detail') or item.get('status')}")
        if len(abnormal) > cfg.notify.max_items:
            lines.append(f"- 其余 {len(abnormal) - cfg.notify.max_items} 条见报告")

    if report.get("errors"):
        lines.append("")
        lines.append("运行错误：")
        for error in report["errors"][:5]:
            lines.append(f"- {error}")

    return title, "\n".join(lines)