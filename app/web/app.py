"""网页控制台的应用层：会话、配置回写、任务触发。

HTTP 细节在 server.py，这里只处理「拿到表单之后该做什么」，
方便单测直接调用，不必起端口。
"""
from __future__ import annotations

import copy
import logging
import os
from pathlib import Path
from typing import Any

from .. import config as config_mod
from ..config import Config, ConfigError, JOB_NAMES
from .auth import (AuthError, LoginThrottle, SessionStore, burn_time,
                   hash_password, load_secret, verify_password)

log = logging.getLogger("intake.web")

ENV_PREFIXES = ("INTAKE_", "MPL_", "EMBY_", "CMS_", "NOTIFY_")


def _int(value: Any, default: int) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _lines(value: str) -> list[str]:
    return [line.strip() for line in str(value or "").splitlines() if line.strip()]


class WebApp:
    def __init__(self, cfg: Config, cfg_path: str, scheduler: Any = None):
        self.cfg = cfg
        self.cfg_path = cfg_path
        self.scheduler = scheduler
        self.sessions = SessionStore(load_secret(cfg.state_dir), hours=cfg.web.session_hours)
        self.throttle = LoginThrottle(cfg.web.max_login_failures, cfg.web.lockout_seconds)
        env_password = os.environ.get("INTAKE_WEB_PASSWORD", "")
        self.password_hash = cfg.web.password_hash or (hash_password(env_password) if env_password else "")

    # ---------- 鉴权 ----------

    def login(self, ip: str, password: str) -> tuple[str | None, str, int]:
        """返回 (会话令牌, 错误信息, 剩余锁定秒数)。"""
        locked = self.throttle.locked_for(ip)
        if locked:
            return None, "", locked
        if not self.password_hash:
            burn_time(password)
            return None, "服务端未配置口令，请先设置 web.password_hash", 0
        if not verify_password(password, self.password_hash):
            self.throttle.fail(ip)
            return None, "口令错误", 0
        self.throttle.reset(ip)
        token, _ = self.sessions.issue("admin")
        return token, "", 0

    def session(self, token: str | None) -> dict | None:
        return self.sessions.verify(token)

    # ---------- 配置回写 ----------

    def env_overrides(self) -> list[str]:
        return sorted(key for key in os.environ if key.startswith(ENV_PREFIXES))

    def save_form(self, form: dict[str, str]) -> tuple[bool, str]:
        raw = copy.deepcopy(self.cfg.raw or {})

        roots = _lines(form.get("library_roots", ""))
        raw["library_roots"] = roots
        raw["window_days"] = _int(form.get("window_days"), self.cfg.window_days)
        raw["metadata_window_days"] = _int(form.get("metadata_window_days"), self.cfg.metadata_window_days)
        raw["dry_run"] = "dry_run" in form
        raw["report_keep_days"] = _int(form.get("report_keep_days"), self.cfg.report_keep_days)

        mp = raw.setdefault("moviepilot", {})
        mp["enabled"] = "moviepilot_enabled" in form
        mp["url"] = form.get("moviepilot_url", "").strip()
        mp["sqlite_path"] = form.get("moviepilot_sqlite", "").strip()
        self._secret(mp, "token", form, "moviepilot_token")

        emby = raw.setdefault("emby", {})
        emby["enabled"] = "emby_enabled" in form
        emby["url"] = form.get("emby_url", "").strip()
        emby["user_id"] = form.get("emby_user_id", "").strip()
        self._secret(emby, "token", form, "emby_token")

        limits = raw.setdefault("limits", {})
        limits["emby_workers"] = _int(form.get("emby_workers"), self.cfg.limits.emby_workers)

        cms = raw.setdefault("cms", {})
        cms["enabled"] = "cms_enabled" in form
        cms["sqlite_path"] = form.get("cms_sqlite", "").strip()
        cms["table"] = form.get("cms_table", "").strip()
        cms["window_days"] = _int(form.get("cms_window_days"), self.cfg.cms.window_days)
        cms["strict"] = "cms_strict" in form

        notify = raw.setdefault("notify", {})
        notify["type"] = form.get("notify_type", "none").strip() or "none"
        notify["only_changes"] = "notify_only_changes" in form
        self._secret(notify, "key", form, "notify_key")
        self._secret(notify, "webhook_url", form, "notify_webhook")

        jobs = []
        for name in JOB_NAMES:
            schedule = form.get(f"job_{name}_schedule", "").strip()
            if not schedule:
                continue
            jobs.append({
                "name": name,
                "schedule": schedule,
                "enabled": f"job_{name}_enabled" in form,
            })
        raw["jobs"] = jobs

        web = raw.setdefault("web", {})
        web["allow_apply"] = "web_allow_apply" in form
        web["session_hours"] = _int(form.get("web_session_hours"), self.cfg.web.session_hours)
        web["max_login_failures"] = _int(form.get("web_max_login_failures"), self.cfg.web.max_login_failures)
        web["lockout_seconds"] = _int(form.get("web_lockout_seconds"), self.cfg.web.lockout_seconds)

        ignore = raw.setdefault("ignore", {})
        ignore["paths"] = _lines(form.get("ignore_paths", ""))
        ignore["titles"] = _lines(form.get("ignore_titles", ""))

        return self._commit(raw, "配置已保存，重启容器后生效")

    def set_password(self, new_password: str, confirm: str) -> tuple[bool, str]:
        if new_password != confirm:
            return False, "两次输入的口令不一致"
        try:
            hashed = hash_password(new_password)
        except AuthError as exc:
            return False, str(exc)
        raw = copy.deepcopy(self.cfg.raw or {})
        raw.setdefault("web", {})["password_hash"] = hashed
        ok, message = self._commit(raw, "口令已更新，请用新口令重新登录")
        if ok:
            self.password_hash = hashed
        return ok, message

    def _secret(self, section: dict[str, Any], key: str, form: dict[str, str], field: str) -> None:
        """密钥字段：留空保持不变，勾选清除才置空，避免误清。"""
        if f"{field}_clear" in form:
            section[key] = ""
            return
        value = form.get(field, "").strip()
        if value:
            section[key] = value

    def _commit(self, raw: dict[str, Any], success: str) -> tuple[bool, str]:
        """先写临时文件校验，通过后才覆盖正式配置，失败不留半截文件。"""
        text = config_mod.dump(raw)
        tmp = Path(f"{self.cfg_path}.new")
        try:
            tmp.write_text(text, encoding="utf-8")
            config_mod.load(str(tmp))
        except ConfigError as exc:
            return False, f"配置未通过校验：{exc}"
        except OSError as exc:
            return False, f"写入临时配置失败：{exc}"
        finally:
            tmp.unlink(missing_ok=True)

        try:
            config_mod.save(self.cfg_path, raw)
            self.cfg = config_mod.load(self.cfg_path)
        except (ConfigError, OSError) as exc:
            return False, f"保存失败：{exc}"
        return True, success

    # ---------- 任务 ----------

    def run_job(self, name: str) -> tuple[bool, str]:
        if name not in JOB_NAMES:
            return False, "未知任务"
        if self.scheduler is None:
            return False, "调度器未启动（可能以 --once 模式运行）"
        # 网页触发默认只读：只有 web.allow_apply 且 dry_run=false 才允许写操作
        apply = bool(self.cfg.web.allow_apply) and not self.cfg.dry_run
        return self.scheduler.submit(name, apply=apply)

    def toggle_job(self, name: str) -> tuple[bool, str]:
        if name not in JOB_NAMES:
            return False, "未知任务"
        raw = copy.deepcopy(self.cfg.raw or {})
        jobs = raw.get("jobs")
        if not isinstance(jobs, list) or not jobs:
            jobs = [{"name": job.name, "schedule": job.schedule, "enabled": job.enabled}
                    for job in self.cfg.jobs]
        found = False
        for entry in jobs:
            if str(entry.get("name")) == name:
                entry["enabled"] = not bool(entry.get("enabled", True))
                found = True
        if not found:
            return False, "配置里没有该任务"
        raw["jobs"] = jobs
        ok, message = self._commit(raw, "任务开关已保存，重启容器后生效")
        return ok, message

    def status(self) -> dict[str, Any]:
        if self.scheduler is None:
            return {"running": None, "pending": [], "jobs": []}
        return self.scheduler.status()