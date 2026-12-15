"""配置加载与校验。

设计原则：
1. 只用标准库 tomllib，零第三方依赖。
2. 环境变量优先级高于配置文件，便于容器部署时注入凭据。
3. 启动即校验，缺项直接失败并明确告知缺什么，不做静默降级。
4. 默认 dry_run=True，任何写操作必须显式开启。
"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class ConfigError(Exception):
    """配置缺失或非法。"""


def _mask(value: str) -> str:
    if not value:
        return "(空)"
    if len(value) <= 8:
        return "***"
    return f"{value[:4]}***{value[-4:]}"


@dataclass
class Limits:
    refresh_series_per_run: int = 10
    list_dirs_per_run: int = 20
    retry_max_attempts: int = 3
    total_timeout_minutes: int = 20
    http_timeout_seconds: int = 15
    http_retries: int = 2


@dataclass
class MoviePilotCfg:
    enabled: bool = True
    url: str = ""
    token: str = ""
    sqlite_path: str = ""          # 可选兜底，API 不可用时直读
    page_size: int = 100
    max_pages: int = 20


@dataclass
class EmbyCfg:
    enabled: bool = True
    url: str = ""
    token: str = ""
    user_id: str = ""


@dataclass
class CmsCfg:
    enabled: bool = False
    sqlite_path: str = ""


@dataclass
class P115Cfg:
    enabled: bool = False
    cookie_file: str = ""
    interval_seconds: float = 1.2


@dataclass
class NotifyCfg:
    type: str = "none"             # none / serverchan / webhook
    key: str = ""
    webhook_url: str = ""
    max_items: int = 15


@dataclass
class Config:
    schedule: str = "10 7 * * *"
    library_root: str = "/media"
    window_days: int = 2
    metadata_window_days: int = 7
    dry_run: bool = True
    state_dir: str = "/config/state"
    report_dir: str = "/config/reports"
    log_dir: str = "/config/logs"
    report_keep_days: int = 30
    limits: Limits = field(default_factory=Limits)
    moviepilot: MoviePilotCfg = field(default_factory=MoviePilotCfg)
    emby: EmbyCfg = field(default_factory=EmbyCfg)
    cms: CmsCfg = field(default_factory=CmsCfg)
    p115: P115Cfg = field(default_factory=P115Cfg)
    notify: NotifyCfg = field(default_factory=NotifyCfg)

    def summary(self) -> str:
        """用于启动日志，全部凭据脱敏。"""
        return (
            f"dry_run={self.dry_run} schedule={self.schedule!r} "
            f"library_root={self.library_root} window={self.window_days}d "
            f"moviepilot={'on' if self.moviepilot.enabled else 'off'}"
            f"({self.moviepilot.url or '-'}, token={_mask(self.moviepilot.token)}) "
            f"emby={'on' if self.emby.enabled else 'off'}"
            f"({self.emby.url or '-'}, token={_mask(self.emby.token)}) "
            f"cms={'on' if self.cms.enabled else 'off'} "
            f"p115={'on' if self.p115.enabled else 'off'} "
            f"notify={self.notify.type}"
        )


def _pick(section: dict[str, Any], key: str, env: str, default: Any) -> Any:
    """环境变量 > 配置文件 > 默认值。"""
    value = os.environ.get(env)
    if value is not None and value != "":
        return value
    return section.get(key, default)


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def load(path: str | None = None) -> Config:
    """加载配置。path 为空时依次尝试 /config/config.toml、./config.toml。"""
    candidates = [path] if path else ["/config/config.toml", "./config.toml"]
    raw: dict[str, Any] = {}
    used: str | None = None
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            with open(candidate, "rb") as handle:
                raw = tomllib.load(handle)
            used = candidate
            break

    if used is None and path:
        raise ConfigError(f"配置文件不存在：{path}")

    cfg = Config()
    cfg.schedule = str(_pick(raw, "schedule", "INTAKE_SCHEDULE", cfg.schedule))
    cfg.library_root = str(_pick(raw, "library_root", "INTAKE_LIBRARY_ROOT", cfg.library_root)).rstrip("/")
    cfg.window_days = _as_int(_pick(raw, "window_days", "INTAKE_WINDOW_DAYS", cfg.window_days), 2)
    cfg.metadata_window_days = _as_int(
        _pick(raw, "metadata_window_days", "INTAKE_METADATA_WINDOW_DAYS", cfg.metadata_window_days), 7
    )
    cfg.dry_run = _as_bool(_pick(raw, "dry_run", "INTAKE_DRY_RUN", cfg.dry_run))
    cfg.state_dir = str(_pick(raw, "state_dir", "INTAKE_STATE_DIR", cfg.state_dir))
    cfg.report_dir = str(_pick(raw, "report_dir", "INTAKE_REPORT_DIR", cfg.report_dir))
    cfg.log_dir = str(_pick(raw, "log_dir", "INTAKE_LOG_DIR", cfg.log_dir))
    cfg.report_keep_days = _as_int(
        _pick(raw, "report_keep_days", "INTAKE_REPORT_KEEP_DAYS", cfg.report_keep_days), 30
    )

    limits = raw.get("limits", {}) or {}
    cfg.limits = Limits(
        refresh_series_per_run=_as_int(limits.get("refresh_series_per_run"), 10),
        list_dirs_per_run=_as_int(limits.get("list_dirs_per_run"), 20),
        retry_max_attempts=_as_int(limits.get("retry_max_attempts"), 3),
        total_timeout_minutes=_as_int(limits.get("total_timeout_minutes"), 20),
        http_timeout_seconds=_as_int(limits.get("http_timeout_seconds"), 15),
        http_retries=_as_int(limits.get("http_retries"), 2),
    )

    mp = raw.get("moviepilot", {}) or {}
    cfg.moviepilot = MoviePilotCfg(
        enabled=_as_bool(_pick(mp, "enabled", "MPL_ENABLED", True)),
        url=str(_pick(mp, "url", "MPL_URL", "")).rstrip("/"),
        token=str(_pick(mp, "token", "MPL_TOKEN", "")),
        sqlite_path=str(_pick(mp, "sqlite_path", "MPL_SQLITE", "")),
        page_size=_as_int(mp.get("page_size"), 100),
        max_pages=_as_int(mp.get("max_pages"), 20),
    )

    emby = raw.get("emby", {}) or {}
    cfg.emby = EmbyCfg(
        enabled=_as_bool(_pick(emby, "enabled", "EMBY_ENABLED", True)),
        url=str(_pick(emby, "url", "EMBY_URL", "")).rstrip("/"),
        token=str(_pick(emby, "token", "EMBY_TOKEN", "")),
        user_id=str(_pick(emby, "user_id", "EMBY_USER_ID", "")),
    )

    cms = raw.get("cms", {}) or {}
    cfg.cms = CmsCfg(
        enabled=_as_bool(_pick(cms, "enabled", "CMS_ENABLED", False)),
        sqlite_path=str(_pick(cms, "sqlite_path", "CMS_SQLITE", "")),
    )

    p115 = raw.get("p115", {}) or {}
    cfg.p115 = P115Cfg(
        enabled=_as_bool(_pick(p115, "enabled", "P115_ENABLED", False)),
        cookie_file=str(_pick(p115, "cookie_file", "P115_COOKIE_FILE", "")),
        interval_seconds=float(p115.get("interval_seconds", 1.2)),
    )

    notify = raw.get("notify", {}) or {}
    cfg.notify = NotifyCfg(
        type=str(_pick(notify, "type", "NOTIFY_TYPE", "none")).lower(),
        key=str(_pick(notify, "key", "NOTIFY_KEY", "")),
        webhook_url=str(_pick(notify, "webhook_url", "NOTIFY_WEBHOOK", "")),
        max_items=_as_int(notify.get("max_items"), 15),
    )

    validate(cfg)
    return cfg


def validate(cfg: Config) -> None:
    """启动即校验，缺项直接失败。"""
    problems: list[str] = []

    if cfg.moviepilot.enabled:
        if not cfg.moviepilot.url:
            problems.append("moviepilot.url 未配置（或设置 MPL_URL）")
        if not cfg.moviepilot.token and not cfg.moviepilot.sqlite_path:
            problems.append("moviepilot.token 与 moviepilot.sqlite_path 至少配置一项")

    if cfg.emby.enabled:
        if not cfg.emby.url:
            problems.append("emby.url 未配置（或设置 EMBY_URL）")
        if not cfg.emby.token:
            problems.append("emby.token 未配置（或设置 EMBY_TOKEN）")

    if cfg.cms.enabled and not cfg.cms.sqlite_path:
        problems.append("cms.enabled=true 但 cms.sqlite_path 未配置")

    if cfg.p115.enabled and not cfg.p115.cookie_file:
        problems.append("p115.enabled=true 但 p115.cookie_file 未配置")

    if cfg.notify.type == "serverchan" and not cfg.notify.key:
        problems.append("notify.type=serverchan 但 notify.key 未配置")
    if cfg.notify.type == "webhook" and not cfg.notify.webhook_url:
        problems.append("notify.type=webhook 但 notify.webhook_url 未配置")
    if cfg.notify.type not in {"none", "serverchan", "webhook"}:
        problems.append(f"notify.type 不支持：{cfg.notify.type}")

    if not Path(cfg.library_root).is_dir():
        problems.append(f"library_root 不存在或未挂载：{cfg.library_root}")

    if problems:
        raise ConfigError("配置校验失败：\n  - " + "\n  - ".join(problems))