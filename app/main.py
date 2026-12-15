"""入口：一次性执行 / 常驻调度 / 自检。

安全默认：
- 不带 --apply 一律 dry-run。
- 常驻模式用文件锁防止重叠执行。
- 收到 SIGTERM 后完成当前轮次再退出。
"""
from __future__ import annotations

import argparse
import fcntl
import logging
import os
import signal
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import clock
from . import config as config_mod
from . import log as log_mod
from . import runner
from .sources.emby import Emby, EmbyError
from .sources.moviepilot import MoviePilot, MoviePilotError

_STOP = False


def _handle_signal(signum, frame):  # noqa: ARG001
    global _STOP
    _STOP = True


def parse_cron(expr: str) -> tuple[int, int]:
    """只支持 'M H * * *' 与 '*/N * * * *'，够用且可预测。"""
    parts = expr.split()
    if len(parts) != 5:
        raise ValueError(f"cron 表达式需 5 段：{expr!r}")
    minute, hour, dom, month, dow = parts
    if dom != "*" or month != "*" or dow != "*":
        raise ValueError("仅支持每天固定时刻，日/月/周字段必须为 *")

    if minute.startswith("*/"):
        step = int(minute[2:])
        if not 1 <= step <= 59:
            raise ValueError("分钟步长需在 1-59")
        return -step, int(hour) if hour != "*" else -1

    return int(minute), int(hour)


def next_run(expr: str, now: datetime | None = None) -> datetime:
    minute, hour = parse_cron(expr)
    now = now or clock.now()

    if minute < 0:  # */N 分钟
        step = -minute
        base = now.replace(second=0, microsecond=0)
        add = step - (base.minute % step)
        return base + timedelta(minutes=add)

    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return target


def _acquire_lock(path: str):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "w", encoding="utf-8")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    handle.write(str(os.getpid()))
    handle.flush()
    return handle


def selfcheck(cfg: config_mod.Config, logger: logging.Logger) -> int:
    """只读自检：配置、连通性、目录可读性。不写任何数据。"""
    failures = 0

    if cfg.moviepilot.enabled:
        try:
            client = MoviePilot(
                cfg.moviepilot.url, cfg.moviepilot.token,
                sqlite_path=cfg.moviepilot.sqlite_path,
                timeout=cfg.limits.http_timeout_seconds,
                retries=cfg.limits.http_retries,
            )
            stats = client.probe()
            logger.info("MoviePilot 连通正常：成功 %d 条，失败 %d 条",
                        stats["success"], stats["failed"])
        except MoviePilotError as exc:
            logger.error("MoviePilot 自检失败：%s", exc)
            failures += 1

    if cfg.emby.enabled:
        try:
            emby = Emby(cfg.emby.url, cfg.emby.token,
                        timeout=cfg.limits.http_timeout_seconds,
                        retries=cfg.limits.http_retries)
            info = emby.probe()
            logger.info("Emby 连通正常：%s v%s", info.get("server"), info.get("version"))
        except EmbyError as exc:
            logger.error("Emby 自检失败：%s", exc)
            failures += 1

    root = Path(cfg.library_root)
    if root.is_dir():
        try:
            next(root.iterdir(), None)
            logger.info("媒体目录可读：%s", root)
        except OSError as exc:
            logger.error("媒体目录不可读：%s（%s）", root, exc)
            failures += 1
    else:
        logger.error("媒体目录不存在：%s", root)
        failures += 1

    for directory in (cfg.state_dir, cfg.report_dir, cfg.log_dir):
        try:
            Path(directory).mkdir(parents=True, exist_ok=True)
            probe = Path(directory) / ".write_test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            logger.info("目录可写：%s", directory)
        except OSError as exc:
            logger.error("目录不可写：%s（%s）", directory, exc)
            failures += 1

    return 0 if failures == 0 else 1


def run_once(cfg: config_mod.Config, logger: logging.Logger) -> int:
    lock = _acquire_lock(f"{cfg.state_dir}/intake.lock")
    if lock is None:
        logger.warning("已有实例在运行，本轮跳过")
        return 0
    try:
        result = runner.run(cfg, logger)
        intake = result.get("intake", {})
        logger.info(
            "本轮完成：条目 %d，正常 %d，缺 strm %d，缺 Emby %d，错误 %d",
            intake.get("total", 0), intake.get("ok", 0),
            intake.get("missing_strm", 0), intake.get("missing_emby", 0),
            len(result.get("errors", [])),
        )
        return 0
    except Exception as exc:  # noqa: BLE001 - 顶层兜底，保证进程不静默退出
        logger.exception("本轮执行异常：%s", exc)
        return 1
    finally:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
            lock.close()
        except OSError:
            pass


def daemon(cfg: config_mod.Config, logger: logging.Logger) -> int:
    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    logger.info("常驻模式启动，计划：%s", cfg.schedule)
    while not _STOP:
        target = next_run(cfg.schedule)
        logger.info("下次执行：%s", target.strftime("%Y-%m-%d %H:%M:%S"))
        while not _STOP and clock.now() < target:
            time.sleep(min(30, max(1, (target - clock.now()).total_seconds())))
        if _STOP:
            break
        run_once(cfg, logger)

    logger.info("收到退出信号，已停止")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="media-intake-doctor",
        description="媒体入库体检：MoviePilot → 本地 strm → Emby 三层核对",
    )
    parser.add_argument("--config", default=None, help="配置文件路径（默认 /config/config.toml）")
    parser.add_argument("--once", action="store_true", help="执行一轮后退出")
    parser.add_argument("--daemon", action="store_true", help="常驻按 schedule 执行")
    parser.add_argument("--check", action="store_true", help="只做配置与连通性自检")
    parser.add_argument("--apply", action="store_true", help="允许写操作（默认只读）")
    parser.add_argument("--dry-run", action="store_true", help="强制只读（覆盖配置）")
    parser.add_argument("--verbose", action="store_true", help="输出调试日志")
    args = parser.parse_args(argv)

    try:
        cfg = config_mod.load(args.config)
    except config_mod.ConfigError as exc:
        print(f"[配置错误] {exc}", file=sys.stderr)
        return 2

    if args.apply:
        cfg.dry_run = False
    if args.dry_run:
        cfg.dry_run = True

    logger = log_mod.setup(cfg.log_dir, logging.DEBUG if args.verbose else logging.INFO)
    logger.info("启动：%s", cfg.summary())

    if args.check:
        return selfcheck(cfg, logger)
    if args.daemon:
        return daemon(cfg, logger)
    return run_once(cfg, logger)


if __name__ == "__main__":
    sys.exit(main())