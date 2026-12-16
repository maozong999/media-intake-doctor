"""命令行入口。

子命令：
  --check     只做连通性与配置自检，不写任何业务数据
  --once      跑一轮后退出（默认演练）
  --daemon    常驻，按 schedule 定时跑，启动先跑一轮
  --health    容器健康检查：看最近一次运行是否成功且未过期
  --apply     允许写操作（刷新元数据），需同时关闭 dry_run
"""
from __future__ import annotations

import argparse
import fcntl
import logging
import os
import signal
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import clock, config as config_mod, cron, log as log_mod, report
from .runner import run_once
from .state import last_run

def setup_logging(log_dir: str, verbose: bool) -> None:
    """复用 app.log：stdout + 文件，且带凭据脱敏过滤器。"""
    log_mod.setup(log_dir, logging.DEBUG if verbose else logging.INFO)


def selfcheck(cfg) -> int:
    """自检：配置、目录、数据源连通性。不写业务数据。"""
    log = logging.getLogger("intake.selfcheck")
    problems: list[str] = []

    log.info("配置：%s", cfg.summary())
    try:
        log.info("调度：%s", cron.parse(cfg.schedule).describe())
    except cron.CronError as exc:
        problems.append(f"schedule 非法：{exc}")

    for name, path in (("state_dir", cfg.state_dir), ("report_dir", cfg.report_dir),
                       ("log_dir", cfg.log_dir)):
        try:
            Path(path).mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=path, prefix=".probe-", delete=True):
                pass
            log.info("%s 可写：%s", name, path)
        except OSError as exc:
            problems.append(f"{name} 不可写：{path}（{exc.__class__.__name__}）")

    for root in cfg.roots():
        if not os.access(root, os.R_OK | os.X_OK):
            problems.append(f"媒体库不可读：{root}（容器内 uid 需有 r-x 权限）")
        else:
            log.info("媒体库可读：%s", root)

    if cfg.moviepilot.enabled:
        from .sources.moviepilot import MoviePilot, MoviePilotError
        mp = MoviePilot(cfg.moviepilot.url, cfg.moviepilot.token,
                        sqlite_path=cfg.moviepilot.sqlite_path,
                        timeout=cfg.limits.http_timeout_seconds, retries=0)
        try:
            log.info("MoviePilot：%s", mp.probe())
        except (MoviePilotError, Exception) as exc:  # noqa: BLE001
            problems.append(f"MoviePilot 不可用：{exc}")

    if cfg.emby.enabled:
        from .sources.emby import Emby, EmbyError
        emby = Emby(cfg.emby.url, cfg.emby.token,
                    timeout=cfg.limits.http_timeout_seconds, retries=0)
        try:
            log.info("Emby：%s", emby.probe())
        except (EmbyError, Exception) as exc:  # noqa: BLE001
            problems.append(f"Emby 不可用：{exc}")

    if cfg.cms.enabled:
        from .sources.cms import Cms, CmsError
        try:
            log.info("CMS：%s", Cms(cfg.cms.sqlite_path, table=cfg.cms.table).probe())
        except CmsError as exc:
            problems.append(f"CMS 不可用：{exc}")

    if problems:
        for problem in problems:
            log.error("自检失败：%s", problem)
        return 1
    log.info("自检通过")
    return 0


def _jobs_state(state_dir: str) -> dict:
    """读调度器落盘的任务状态；读不到就当没有。"""
    import json

    path = Path(state_dir) / "jobs.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    jobs = data.get("jobs") if isinstance(data, dict) else None
    return jobs if isinstance(jobs, dict) else {}


def health(cfg) -> int:
    """容器健康检查：最近一次运行成功，且不超过 2 个调度周期。"""
    log = logging.getLogger("intake.health")
    intake_enabled = any(job.name == "intake" and job.enabled for job in cfg.jobs)

    if not intake_enabled:
        # 只开了巡检类任务时，看调度器里最近一次任务结果
        state = _jobs_state(cfg.state_dir)
        if not state:
            log.error("尚无任务运行记录")
            return 1
        name, latest = max(state.items(), key=lambda kv: str(kv[1].get("stamp") or ""))
        if not latest.get("ok"):
            log.error("最近一次任务 %s 失败：%s", name, latest.get("stamp"))
            return 1
        try:
            interval = cron.parse(
                next((j.schedule for j in cfg.jobs if j.name == name), cfg.schedule)
            ).interval_seconds()
        except cron.CronError:
            interval = 86400
        age = clock.now().timestamp() - float(latest.get("epoch") or 0)
        if age > max(interval * 2, 3600):
            log.error("最近一次任务 %s 已过期：%.0f 秒前", name, age)
            return 1
        log.info("健康：最近任务 %s 于 %s", name, latest.get("stamp"))
        return 0

    info = last_run(cfg.state_dir)
    if not info:
        log.error("尚无运行记录")
        return 1
    if not info.get("ok"):
        log.error("最近一次运行失败：%s", info.get("stamp"))
        return 1
    try:
        schedule = cron.parse(cfg.schedule)
        interval = schedule.interval_seconds()
    except cron.CronError:
        interval = 86400
    age = clock.now().timestamp() - float(info.get("epoch") or 0)
    if age > max(interval * 2, 3600):
        log.error("最近一次运行已过期：%.0f 秒前", age)
        return 1
    log.info("健康：最近运行 %s", info.get("stamp"))
    return 0


def _acquire_lock(state_dir: str):
    Path(state_dir).mkdir(parents=True, exist_ok=True)
    path = Path(state_dir) / "intake.lock"
    handle = open(path, "a+", encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def daemon(cfg, apply: bool, cfg_path: str = "") -> int:
    log = logging.getLogger("intake.daemon")
    lock = _acquire_lock(cfg.state_dir)
    if lock is None:
        log.error("已有实例在运行，退出")
        return 1

    stop = {"flag": False}

    def _stop(signum, _frame):
        log.info("收到信号 %s，正在退出", signum)
        stop["flag"] = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    from .jobs import Scheduler

    scheduler = Scheduler(cfg, apply=apply)
    scheduler.start()
    log.info("调度器已启动，任务：%s", ", ".join(j.name for j in cfg.jobs) or "无")

    httpd = None
    if cfg.web.enabled:
        from .web import server as web_server
        from .web.app import WebApp

        web_app = WebApp(cfg, cfg_path or "", scheduler)
        httpd = web_server.serve(web_app)
        threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.5},
                         name="web", daemon=True).start()
    else:
        log.info("网页控制台未启用（web.enabled=false）")

    while not stop["flag"]:
        time.sleep(0.5)

    scheduler.stop()
    if httpd is not None:
        httpd.shutdown()
        httpd.server_close()
    lock.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="media-intake-doctor", description="媒体入库体检")
    parser.add_argument("--config", default=os.environ.get("MID_CONFIG", "/config/config.toml"))
    parser.add_argument("--check", action="store_true", help="只做自检")
    parser.add_argument("--once", action="store_true", help="跑一轮后退出")
    parser.add_argument("--daemon", action="store_true", help="常驻定时运行")
    parser.add_argument("--web", action="store_true", help="只启动网页控制台（含调度器）")
    parser.add_argument("--set-password", metavar="PWD",
                        help="生成网页登录口令哈希，写入配置的 web.password_hash")
    parser.add_argument("--health", action="store_true", help="健康检查")
    parser.add_argument("--apply", action="store_true", help="允许写操作")
    parser.add_argument("--dry-run", action="store_true", help="强制演练")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--demo", action="store_true",
                        help="离线演示：用内置假数据跑一遍，不连任何服务")
    parser.add_argument("--version", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.version:
        print(report.VERSION)
        return 0

    if args.demo:
        from . import demo

        try:
            return demo.run(os.environ.get("INTAKE_REPORT_DIR") or None)
        except demo.DemoError as exc:
            print(f"演示模式失败：{exc}", file=sys.stderr)
            return 2

    if args.set_password:
        from .web.auth import AuthError, hash_password

        try:
            print(hash_password(args.set_password))
        except AuthError as exc:
            print(f"口令不合规：{exc}", file=sys.stderr)
            return 2
        return 0

    try:
        cfg = config_mod.load(args.config)
    except config_mod.ConfigError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        return 2

    setup_logging(cfg.log_dir, args.verbose)
    log = logging.getLogger("intake.main")

    if args.dry_run:
        cfg.dry_run = True
    apply = bool(args.apply) and not cfg.dry_run
    if args.apply and cfg.dry_run:
        log.warning("配置为 dry_run，--apply 被忽略；如需写入请设置 dry_run=false")

    if args.check:
        return selfcheck(cfg)
    if args.health:
        return health(cfg)
    if args.web:
        if not cfg.web.enabled:
            log.error("web.enabled=false，无法启动网页控制台；请先在配置中开启并设置口令")
            return 2
        return daemon(cfg, apply, args.config)
    if args.daemon:
        return daemon(cfg, apply, args.config)
    if args.once:
        result = run_once(cfg, apply=apply)
        log.info("完成：ok=%s 报告=%s", result.ok, result.paths.get("markdown", ""))
        return 0 if result.ok else 1

    build_parser().print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
