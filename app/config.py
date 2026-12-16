"""配置加载与校验。

设计原则：
1. 只用标准库 tomllib，零第三方依赖。
2. 环境变量优先级高于配置文件，便于容器部署时注入凭据。
3. 启动即校验，缺项直接失败并明确告知缺什么，不做静默降级。
4. 默认 dry_run=True，任何写操作必须显式开启。
5. 配置里出现的每一项都必须真的被代码用到；做不到的功能宁可报错，
   也不留「看起来能开、其实没实现」的假开关。
"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import clock, cron


class ConfigError(Exception):
    """配置缺失或非法。"""


# 镜像内置的定时任务。名字固定，避免网页上出现「配置了但没实现」的假任务。
JOB_NAMES = ("intake", "metadata", "cms", "strm_gap", "season_dup")

JOB_LABELS = {
    "intake": "入库体检（MoviePilot → 本地 strm → Emby）",
    "metadata": "元数据新鲜度（nfo 有内容但 Emby 未生效）",
    "cms": "CMS 只读核对（孤儿记录 / 未登记）",
    "strm_gap": "strm 缺口巡检（按 MoviePilot 整理记录核对本地）",
    "season_dup": "重复季目录巡检（只报告，不删除）",
}


def _mask(value: str) -> str:
    if not value:
        return "(空)"
    if len(value) <= 8:
        return "***"
    return f"{value[:4]}***{value[-4:]}"


@dataclass
class Limits:
    refresh_series_per_run: int = 10
    retry_max_attempts: int = 3
    total_timeout_minutes: int = 20
    http_timeout_seconds: int = 15
    http_retries: int = 2
    emby_workers: int = 4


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
    table: str = ""                # 留空自动探测
    window_days: int = 7
    strict: bool = False           # true 时 CMS 缺口计入异常并推送


@dataclass
class NotifyCfg:
    type: str = "none"             # none / serverchan / webhook
    key: str = ""
    webhook_url: str = ""
    max_items: int = 15
    only_changes: bool = True      # 只推新增异常与恢复项，持续异常不重复推


@dataclass
class IgnoreCfg:
    paths: list[str] = field(default_factory=list)
    titles: list[str] = field(default_factory=list)


@dataclass
class WebCfg:
    """网页控制台。

    默认关闭：公开镜像不能默认开一个没有口令的管理界面。
    开启必须同时满足 enabled=true 且配置了口令（password_hash 或
    INTAKE_WEB_PASSWORD），否则启动直接失败，不做「空口令放行」。
    """
    enabled: bool = False
    bind: str = "0.0.0.0"
    port: int = 8080
    password_hash: str = ""
    session_hours: int = 12
    allow_apply: bool = False      # 网页上是否允许触发写操作（刷新元数据）
    max_login_failures: int = 5
    lockout_seconds: int = 300


@dataclass
class JobCfg:
    """一个定时任务：名字 + cron + 开关。"""
    name: str = "intake"
    schedule: str = "10 7 * * *"
    enabled: bool = True


@dataclass
class Config:
    schedule: str = "10 7 * * *"
    library_root: str = "/media"
    library_roots: list[str] = field(default_factory=list)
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
    notify: NotifyCfg = field(default_factory=NotifyCfg)
    ignore: IgnoreCfg = field(default_factory=IgnoreCfg)
    web: WebCfg = field(default_factory=WebCfg)
    jobs: list[JobCfg] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)   # 原始 TOML，供网页配置页回写

    def roots(self) -> list[str]:
        """实际生效的媒体库根目录列表。"""
        if self.library_roots:
            return list(self.library_roots)
        return [self.library_root] if self.library_root else []

    def summary(self) -> str:
        """用于启动日志，全部凭据脱敏。"""
        try:
            schedule_text = cron.parse(self.schedule).describe()
        except cron.CronError:
            schedule_text = self.schedule
        return (
            f"dry_run={self.dry_run} schedule={schedule_text} "
            f"library_roots={','.join(self.roots())} window={self.window_days}d "
            f"tz={clock.offset_label()} "
            f"moviepilot={'on' if self.moviepilot.enabled else 'off'}"
            f"({self.moviepilot.url or '-'}, token={_mask(self.moviepilot.token)}) "
            f"emby={'on' if self.emby.enabled else 'off'}"
            f"({self.emby.url or '-'}, token={_mask(self.emby.token)}) "
            f"cms={'on' if self.cms.enabled else 'off'} "
            f"notify={self.notify.type} "
            f"web={'on' if self.web.enabled else 'off'}"
            f"({self.web.bind}:{self.web.port}, apply={'on' if self.web.allow_apply else 'off'}) "
            f"jobs={','.join(f'{job.name}@{job.schedule}' for job in self.jobs if job.enabled) or '-'}"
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


def _as_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value if str(item).strip()]
    if isinstance(value, str) and value.strip():
        return [part.strip() for part in value.split(",") if part.strip()]
    return []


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
    roots_raw = raw.get("library_roots")
    if isinstance(roots_raw, list):
        cfg.library_roots = [str(item).rstrip("/") for item in roots_raw if str(item).strip()]
    env_roots = os.environ.get("INTAKE_LIBRARY_ROOTS", "").strip()
    if env_roots:
        cfg.library_roots = [part.strip().rstrip("/") for part in env_roots.split(",") if part.strip()]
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
        retry_max_attempts=_as_int(limits.get("retry_max_attempts"), 3),
        total_timeout_minutes=_as_int(limits.get("total_timeout_minutes"), 20),
        http_timeout_seconds=_as_int(limits.get("http_timeout_seconds"), 15),
        http_retries=_as_int(limits.get("http_retries"), 2),
        emby_workers=_as_int(limits.get("emby_workers"), 4),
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
        table=str(cms.get("table") or ""),
        window_days=_as_int(cms.get("window_days"), 7),
        strict=_as_bool(cms.get("strict", False)),
    )

    notify = raw.get("notify", {}) or {}
    cfg.notify = NotifyCfg(
        type=str(_pick(notify, "type", "NOTIFY_TYPE", "none")).lower(),
        key=str(_pick(notify, "key", "NOTIFY_KEY", "")),
        webhook_url=str(_pick(notify, "webhook_url", "NOTIFY_WEBHOOK", "")),
        max_items=_as_int(notify.get("max_items"), 15),
        only_changes=_as_bool(notify.get("only_changes", True)),
    )

    ignore = raw.get("ignore", {}) or {}
    cfg.ignore = IgnoreCfg(
        paths=_as_list(ignore.get("paths")),
        titles=_as_list(ignore.get("titles")),
    )

    web = raw.get("web", {}) or {}
    cfg.web = WebCfg(
        enabled=_as_bool(_pick(web, "enabled", "INTAKE_WEB_ENABLED", False)),
        bind=str(_pick(web, "bind", "INTAKE_WEB_BIND", "0.0.0.0")),
        port=_as_int(_pick(web, "port", "INTAKE_WEB_PORT", 8080), 8080),
        password_hash=str(_pick(web, "password_hash", "INTAKE_WEB_PASSWORD_HASH", "")),
        session_hours=_as_int(web.get("session_hours"), 12),
        allow_apply=_as_bool(_pick(web, "allow_apply", "INTAKE_WEB_ALLOW_APPLY", False)),
        max_login_failures=_as_int(web.get("max_login_failures"), 5),
        lockout_seconds=_as_int(web.get("lockout_seconds"), 300),
    )

    jobs_raw = raw.get("jobs")
    cfg.jobs = []
    if isinstance(jobs_raw, list):
        for entry in jobs_raw:
            if not isinstance(entry, dict):
                continue
            cfg.jobs.append(JobCfg(
                name=str(entry.get("name") or "").strip(),
                schedule=str(entry.get("schedule") or cfg.schedule).strip(),
                enabled=_as_bool(entry.get("enabled", True)),
            ))
    if not cfg.jobs:
        # 兼容 0.2.x：没有 [[jobs]] 时，顶层 schedule 就是一个 intake 任务
        cfg.jobs = [JobCfg(name="intake", schedule=cfg.schedule, enabled=True)]

    cfg.raw = raw
    validate(cfg, raw=raw)
    return cfg


def validate(cfg: Config, *, raw: dict[str, Any] | None = None) -> None:
    """启动即校验，缺项直接失败。"""
    problems: list[str] = []

    try:
        cron.parse(cfg.schedule)
    except cron.CronError as exc:
        problems.append(f"schedule 非法：{exc}")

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

    # 115 巡检因风控风险不纳入镜像，配置里保留字段只为兼容旧文件
    if raw and isinstance(raw.get("p115"), dict) and _as_bool(raw["p115"].get("enabled", False)):
        problems.append(
            "p115.enabled=true 已不再支持：115 目录巡检会显著增加风控风险，"
            "镜像内不实现，请改为 false 并在宿主机侧处理"
        )

    if cfg.notify.type == "serverchan" and not cfg.notify.key:
        problems.append("notify.type=serverchan 但 notify.key 未配置")
    if cfg.notify.type == "webhook" and not cfg.notify.webhook_url:
        problems.append("notify.type=webhook 但 notify.webhook_url 未配置")
    if cfg.notify.type not in {"none", "serverchan", "webhook"}:
        problems.append(f"notify.type 不支持：{cfg.notify.type}")

    if cfg.limits.total_timeout_minutes <= 0:
        problems.append("limits.total_timeout_minutes 必须大于 0")
    if cfg.limits.refresh_series_per_run < 0:
        problems.append("limits.refresh_series_per_run 不能为负")
    if not 1 <= cfg.limits.emby_workers <= 16:
        problems.append("limits.emby_workers 需在 1~16 之间")

    roots = cfg.roots()
    if not roots:
        problems.append("library_root / library_roots 未配置")
    for root in roots:
        if not Path(root).is_dir():
            problems.append(f"媒体库根目录不存在或未挂载：{root}")

    seen_jobs: set[str] = set()
    for job in cfg.jobs:
        if job.name not in JOB_NAMES:
            problems.append(f"jobs.name 不支持：{job.name!r}（可选：{', '.join(JOB_NAMES)}）")
        if job.name in seen_jobs:
            problems.append(f"jobs.name 重复：{job.name}")
        seen_jobs.add(job.name)
        try:
            cron.parse(job.schedule)
        except cron.CronError as exc:
            problems.append(f"jobs[{job.name}].schedule 非法：{exc}")

    if cfg.web.enabled:
        if not cfg.web.password_hash and not os.environ.get("INTAKE_WEB_PASSWORD"):
            problems.append(
                "web.enabled=true 但未设置口令：请用 --set-password 生成 password_hash，"
                "或设置环境变量 INTAKE_WEB_PASSWORD"
            )
        if cfg.web.password_hash and not cfg.web.password_hash.startswith("pbkdf2_sha256$"):
            problems.append("web.password_hash 格式非法，请用 --set-password 重新生成")
        if not 1 <= cfg.web.port <= 65535:
            problems.append("web.port 需在 1~65535 之间")
        if not 1 <= cfg.web.session_hours <= 720:
            problems.append("web.session_hours 需在 1~720 之间")
        if cfg.web.max_login_failures < 1:
            problems.append("web.max_login_failures 至少为 1")
        if cfg.web.lockout_seconds < 0:
            problems.append("web.lockout_seconds 不能为负")

    if problems:
        raise ConfigError("配置校验失败：\n  - " + "\n  - ".join(problems))


def ignored(cfg: Config, *, key: str, title: str) -> bool:
    """忽略列表：按 dest 前缀或标题关键字静音长期异常。"""
    for prefix in cfg.ignore.paths:
        if key == prefix or key.startswith(prefix.rstrip("/") + "/"):
            return True
    lowered = (title or "").lower()
    for word in cfg.ignore.titles:
        if word.lower() in lowered:
            return True
    return False


# ---------------------------------------------------------------- 回写配置

def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        # JSON 字符串转义与 TOML basic string 兼容，省得自己写转义表
        import json
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    raise TypeError(f"无法写入 TOML 的类型：{type(value).__name__}")


def dump(raw: dict[str, Any]) -> str:
    """把原始配置字典写回 TOML 文本。

    只处理本项目用到的形态：标量、字符串数组、[table]、[[array of tables]]。
    未知但合法的键会原样保留，避免网页保存一次就把用户手写的注释外内容吃掉。
    """
    scalars: dict[str, Any] = {}
    tables: dict[str, dict[str, Any]] = {}
    arrays: dict[str, list[dict[str, Any]]] = {}
    for key, value in raw.items():
        if isinstance(value, dict):
            tables[key] = value
        elif isinstance(value, list) and value and all(isinstance(item, dict) for item in value):
            arrays[key] = value
        else:
            scalars[key] = value

    lines: list[str] = []
    for key, value in scalars.items():
        lines.append(f"{key} = {_toml_value(value)}")
    for name, table in tables.items():
        lines.append("")
        lines.append(f"[{name}]")
        for key, value in table.items():
            lines.append(f"{key} = {_toml_value(value)}")
    for name, entries in arrays.items():
        for entry in entries:
            lines.append("")
            lines.append(f"[[{name}]]")
            for key, value in entry.items():
                lines.append(f"{key} = {_toml_value(value)}")
    return "\n".join(lines).strip() + "\n"


def save(path: str, raw: dict[str, Any]) -> None:
    """原子写配置，先备份旧文件。

    配置里有 token，权限固定 600；备份同样 600，且只保留一份。
    """
    import shutil
    import tempfile

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    text = dump(raw)

    if target.is_file():
        backup = target.with_suffix(target.suffix + ".bak")
        try:
            shutil.copy2(target, backup)
            os.chmod(backup, 0o600)
        except OSError:
            pass

    fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=".config_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
    except OSError:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise