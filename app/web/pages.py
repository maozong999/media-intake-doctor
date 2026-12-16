"""网页各页面的 HTML 组装。

页面全部服务端渲染、零 JavaScript：公开镜像里少一段脚本就少一类 XSS 面，
也避免用户在内网旧浏览器上打不开。所有动态值都经 render.escape。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .. import clock
from ..config import JOB_LABELS, JOB_NAMES, Config
from . import render
from .render import escape, layout, md_to_html

KIND_LABELS = {
    "intake": "完整体检",
    "metadata": "元数据新鲜度",
    "cms": "CMS 核对",
    "strm_gap": "strm 缺口",
    "season_dup": "重复季目录",
}


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _stat(label: str, value: Any, tone: str = "") -> str:
    cls = f"stat {tone}".strip()
    return f'<div class="{cls}"><div class="k">{escape(label)}</div><div class="v">{escape(value)}</div></div>'


def _flash(message: str, ok: bool = True) -> str:
    if not message:
        return ""
    return f'<div class="flash {"ok" if ok else "bad"}">{escape(message)}</div>'


def _csrf(token: str) -> str:
    return f'<input type="hidden" name="csrf" value="{escape(token)}">'


# ---------------------------------------------------------------- 概览

def dashboard(cfg: Config, *, version: str, csrf: str, flash: str = "",
              flash_ok: bool = True, status: dict[str, Any] | None = None) -> str:
    report_dir = Path(cfg.report_dir)
    intake = _read_json(report_dir / "latest.json")
    summary = intake.get("summary") or {}
    changes = intake.get("changes") or {}
    meta = intake.get("metadata") or {}
    cms = intake.get("cms") or {}
    strm = _read_json(report_dir / "latest-strm_gap.json")
    season = _read_json(report_dir / "latest-season_dup.json")

    stamp = intake.get("stamp") or "尚未运行"
    ok = bool(intake.get("ok")) if intake else False
    tone = "ok" if ok else ("bad" if intake else "")

    stats = "".join([
        _stat("最近体检", stamp, tone),
        _stat("异常条目", summary.get("abnormal", 0), "bad" if summary.get("abnormal") else "ok"),
        _stat("本地缺集", summary.get("missing_local", 0), "warn" if summary.get("missing_local") else "ok"),
        _stat("Emby 缺集", summary.get("missing_emby", 0), "warn" if summary.get("missing_emby") else "ok"),
        _stat("新增异常", changes.get("new", 0), "bad" if changes.get("new") else "ok"),
        _stat("已恢复", changes.get("recovered", 0), "ok"),
        _stat("strm 缺口", strm.get("gap_count", "-"), "warn" if strm.get("gap_count") else "ok"),
        _stat("重复季目录", season.get("duplicate_count", "-"),
              "warn" if season.get("duplicate_count") else "ok"),
    ])

    mode = "演练（不写入）" if cfg.dry_run else "执行（允许写入）"
    apply_note = "网页可触发写操作" if cfg.web.allow_apply else "网页只读"
    meta_line = (
        f"模式：{mode}　·　{apply_note}　·　时区 {escape(clock.offset_label())}　·　"
        f"媒体库 {escape(', '.join(cfg.roots()) or '-')}"
    )

    running = (status or {}).get("running")
    running_line = f'<p class="muted">正在运行：{escape(running)}</p>' if running else ""

    jobs_rows = []
    for job in (status or {}).get("jobs", []):
        last = job.get("last") or {}
        last_text = last.get("stamp") or "未运行"
        state = "成功" if last.get("ok") else ("失败" if last else "-")
        tone_cls = "ok" if last.get("ok") else ("bad" if last else "")
        jobs_rows.append(
            f"<tr><td>{escape(job.get('label'))}</td><td>{escape(job.get('describe'))}</td>"
            f"<td>{escape(job.get('next_run'))}</td><td>{escape(last_text)}</td>"
            f'<td><span class="tag {tone_cls}">{escape(state)}</span></td></tr>'
        )
    jobs_table = (
        '<div class="table-wrap"><table><thead><tr><th>任务</th><th>节奏</th>'
        "<th>下次</th><th>上次</th><th>结果</th></tr></thead><tbody>"
        + "".join(jobs_rows) + "</tbody></table></div>"
        if jobs_rows else '<p class="muted">没有启用的任务。</p>'
    )

    errors = intake.get("errors") or []
    error_block = ""
    if errors:
        error_block = (
            '<div class="card"><h2>最近一轮错误</h2><ul>'
            + "".join(f"<li>{escape(item)}</li>" for item in errors[:10])
            + "</ul></div>"
        )

    body = f"""
{_flash(flash, flash_ok)}
<div class="card">
  <h2>运行状态</h2>
  <div class="grid">{stats}</div>
  <p class="muted" style="margin:14px 0 0">{meta_line}</p>
  {running_line}
</div>
<div class="card">
  <h2>快捷操作</h2>
  <div class="row">
    <form method="post" action="/jobs/run" style="margin:0">
      {_csrf(csrf)}
      <input type="hidden" name="name" value="intake">
      <button class="primary" type="submit">立即体检</button>
    </form>
    <form method="post" action="/jobs/run" style="margin:0">
      {_csrf(csrf)}
      <input type="hidden" name="name" value="strm_gap">
      <button type="submit">查 strm 缺口</button>
    </form>
    <a class="btn" href="/reports">查看报告</a>
    <a class="btn" href="/config">修改配置</a>
  </div>
  <p class="muted" style="margin:12px 0 0">
    任务在后台执行，完成后刷新本页即可看到结果。默认只读，不会改动媒体库。
  </p>
</div>
<div class="card">
  <h2>任务节奏</h2>
  {jobs_table}
</div>
{error_block}
"""
    return layout("概览", body, active="/", user="admin", version=version)


# ---------------------------------------------------------------- 报告

def report_list(cfg: Config, *, version: str) -> str:
    directory = Path(cfg.report_dir)
    rows = []
    if directory.is_dir():
        files = sorted(directory.glob("report-*.md"), reverse=True)[:60]
        for path in files:
            name = path.name
            kind = "intake"
            for candidate in KIND_LABELS:
                if name.startswith(f"report-{candidate}-"):
                    kind = candidate
                    break
            rows.append(
                f'<tr><td>{escape(KIND_LABELS.get(kind, kind))}</td>'
                f'<td><a href="/reports/{escape(kind)}?file={escape(name)}">{escape(name)}</a></td></tr>'
            )
    table = (
        '<div class="table-wrap"><table><thead><tr><th>类型</th><th>文件</th></tr></thead>'
        "<tbody>" + "".join(rows) + "</tbody></table></div>"
        if rows else '<p class="muted">还没有报告，先跑一轮体检。</p>'
    )
    body = f"""
<div class="card">
  <h2>报告列表</h2>
  <p class="muted">保留 {escape(cfg.report_keep_days)} 天，最新一份在 <code>latest*.md</code>。</p>
  {table}
</div>"""
    return layout("报告", body, active="/reports", user="admin", version=version)


def report_view(cfg: Config, kind: str, *, version: str, filename: str = "") -> str:
    directory = Path(cfg.report_dir)
    label = KIND_LABELS.get(kind, kind)
    text = ""
    used = ""
    if filename:
        # 只允许读取报告目录下真实存在的 report-*.md，杜绝路径穿越
        candidate = directory / Path(filename).name
        if candidate.is_file() and candidate.name.startswith("report-") and candidate.suffix == ".md":
            text = candidate.read_text(encoding="utf-8", errors="replace")
            used = candidate.name
    if not text:
        latest = directory / ("latest.md" if kind == "intake" else f"latest-{kind}.md")
        if latest.is_file():
            text = latest.read_text(encoding="utf-8", errors="replace")
            used = latest.name
    content = md_to_html(text) if text else '<p class="muted">暂无报告。</p>'
    body = f"""
<div class="card">
  <div class="row" style="justify-content:space-between">
    <h2 style="margin:0">{escape(label)}</h2>
    <a class="btn" href="/reports">返回列表</a>
  </div>
  <p class="muted">来源：{escape(used or '-')}</p>
  <div class="report">{content}</div>
</div>"""
    return layout(label, body, active="/reports", user="admin", version=version)


# ---------------------------------------------------------------- 任务

def jobs_page(cfg: Config, *, version: str, csrf: str, status: dict[str, Any],
              flash: str = "", flash_ok: bool = True) -> str:
    rows = []
    for job in status.get("jobs", []):
        name = job.get("name")
        last = job.get("last") or {}
        last_text = last.get("stamp") or "未运行"
        state = "成功" if last.get("ok") else ("失败" if last else "-")
        tone = "ok" if last.get("ok") else ("bad" if last else "")
        summary = last.get("summary") or {}
        summary_text = "，".join(f"{k}={v}" for k, v in summary.items() if not isinstance(v, (list, dict)))
        toggle = "停用" if job.get("enabled") else "启用"
        rows.append(f"""
<tr>
  <td><strong>{escape(job.get('label'))}</strong><br><span class="muted">{escape(name)}</span></td>
  <td>{escape(job.get('describe'))}<br><span class="muted">{escape(job.get('schedule'))}</span></td>
  <td>{escape(job.get('next_run'))}</td>
  <td>{escape(last_text)}<br><span class="tag {tone}">{escape(state)}</span>
      <br><span class="muted">{escape(summary_text)}</span></td>
  <td>
    <div class="row">
      <form method="post" action="/jobs/run" style="margin:0">
        {_csrf(csrf)}<input type="hidden" name="name" value="{escape(name)}">
        <button type="submit">立即运行</button>
      </form>
      <form method="post" action="/jobs/toggle" style="margin:0">
        {_csrf(csrf)}<input type="hidden" name="name" value="{escape(name)}">
        <button type="submit">{toggle}</button>
      </form>
      <a class="btn" href="/reports/{escape(name)}">看报告</a>
    </div>
  </td>
</tr>""")

    running = status.get("running")
    pending = status.get("pending") or []
    queue_line = ""
    if running or pending:
        queue_line = (
            f'<p class="muted">正在运行：{escape(running or "-")}　排队：'
            f'{escape(", ".join(pending) or "-")}</p>'
        )

    body = f"""
{_flash(flash, flash_ok)}
<div class="card">
  <h2>定时任务</h2>
  <p class="muted">
    同一时刻只跑一个任务，避免同时打 Emby。所有任务默认只读；
    只有「完整体检」在 dry_run=false 且允许写时才会刷新元数据。
  </p>
  {queue_line}
  <div class="table-wrap"><table>
    <thead><tr><th>任务</th><th>节奏</th><th>下次</th><th>上次</th><th>操作</th></tr></thead>
    <tbody>{''.join(rows)}</tbody>
  </table></div>
</div>"""
    return layout("定时任务", body, active="/jobs", user="admin", version=version)


# ---------------------------------------------------------------- 配置

def _text(name: str, label: str, value: Any, *, hint: str = "", type_: str = "text") -> str:
    hint_html = f'<div class="muted" style="font-size:12px">{escape(hint)}</div>' if hint else ""
    return (
        f'<label for="{name}">{escape(label)}</label>'
        f'<input id="{name}" name="{name}" type="{type_}" value="{escape(value)}">'
        f"{hint_html}"
    )


def _check(name: str, label: str, checked: bool, *, hint: str = "") -> str:
    hint_html = f' <span class="muted" style="font-size:12px">{escape(hint)}</span>' if hint else ""
    return (
        f'<label style="display:flex;gap:8px;align-items:center;color:var(--text)">'
        f'<input type="checkbox" name="{name}" value="1"{" checked" if checked else ""} '
        f'style="width:auto">{escape(label)}{hint_html}</label>'
    )


def _secret(name: str, label: str, configured: bool, *, hint: str = "") -> str:
    state = "已配置（留空保持不变）" if configured else "未配置"
    return (
        f'<label for="{name}">{escape(label)} <span class="muted">· {escape(state)}</span></label>'
        f'<input id="{name}" name="{name}" type="password" value="" autocomplete="new-password">'
        f'<label style="display:flex;gap:8px;align-items:center;color:var(--text)">'
        f'<input type="checkbox" name="{name}_clear" value="1" style="width:auto">清除该项</label>'
        + (f'<div class="muted" style="font-size:12px">{escape(hint)}</div>' if hint else "")
    )


def config_page(cfg: Config, *, version: str, csrf: str, flash: str = "",
                flash_ok: bool = True, env_overrides: list[str] | None = None) -> str:
    env_note = ""
    if env_overrides:
        env_note = (
            '<div class="flash bad">以下环境变量正在覆盖配置文件，网页保存的值不会生效：'
            + escape(", ".join(env_overrides)) + "</div>"
        )

    job_rows = []
    for name in JOB_NAMES:
        job = next((item for item in cfg.jobs if item.name == name), None)
        schedule = job.schedule if job else ""
        enabled = job.enabled if job else False
        job_rows.append(f"""
<tr>
  <td>{escape(JOB_LABELS.get(name, name))}<br><span class="muted">{escape(name)}</span></td>
  <td><input name="job_{escape(name)}_schedule" type="text" value="{escape(schedule)}"
             placeholder="10 7 * * *"></td>
  <td><input type="checkbox" name="job_{escape(name)}_enabled" value="1"
             {"checked" if enabled else ""} style="width:auto"></td>
</tr>""")

    body = f"""
{_flash(flash, flash_ok)}
{env_note}
<form method="post" action="/config">
  {_csrf(csrf)}
  <div class="card">
    <h2>基础</h2>
    <label for="library_roots">媒体库根目录（每行一个）</label>
    <textarea id="library_roots" name="library_roots" rows="3">{escape(chr(10).join(cfg.roots()))}</textarea>
    <div class="muted" style="font-size:12px">容器内路径，需与挂载一致</div>
    {_text("window_days", "体检窗口（天）", cfg.window_days, type_="number", hint="只看最近 N 天的整理记录")}
    {_text("metadata_window_days", "元数据窗口（天）", cfg.metadata_window_days, type_="number")}
    {_check("metadata_check_episodes", "元数据下钻到分集", cfg.metadata_check_episodes,
            hint="剧级正常但分集标题占位/无剧照的情况很常见，建议开启")}
    {_text("refresh_per_day", "单条每日刷新上限", cfg.limits.refresh_per_day, type_="number",
           hint="同一条记录每天最多刷新几次，防止反复刷同一部剧")}
    {_check("dry_run", "演练模式（不写入）", cfg.dry_run, hint="关闭后仍需 --apply 才会真正刷新")}
    {_text("report_keep_days", "报告保留（天）", cfg.report_keep_days, type_="number")}
    {_check("trust_proxy", "信任反向代理头", cfg.web.trust_proxy,
            hint="仅在容器前有可信反代时开启，否则客户端 IP 可被伪造")}
    {_check("secure_cookie", "Cookie 仅 HTTPS", cfg.web.secure_cookie,
            hint="启用 HTTPS 后开启，纯 HTTP 访问会登录失败")}
  </div>

  <div class="card">
    <h2>MoviePilot</h2>
    {_check("moviepilot_enabled", "启用", cfg.moviepilot.enabled)}
    {_text("moviepilot_url", "地址", cfg.moviepilot.url, hint="例如 http://moviepilot:3000")}
    {_secret("moviepilot_token", "API Token", bool(cfg.moviepilot.token))}
    {_text("moviepilot_sqlite", "SQLite 兜底路径", cfg.moviepilot.sqlite_path, hint="API 不可用时直读，可留空")}
  </div>

  <div class="card">
    <h2>Emby</h2>
    {_check("emby_enabled", "启用", cfg.emby.enabled)}
    {_text("emby_url", "地址", cfg.emby.url)}
    {_secret("emby_token", "API Key", bool(cfg.emby.token))}
    {_text("emby_user_id", "用户 ID", cfg.emby.user_id, hint="留空则用第一个管理员")}
    {_text("emby_workers", "分集并发", cfg.limits.emby_workers, type_="number", hint="1~16，默认 4")}
  </div>

  <div class="card">
    <h2>CMS（只读）</h2>
    {_check("cms_enabled", "启用", cfg.cms.enabled)}
    {_text("cms_sqlite", "数据库路径", cfg.cms.sqlite_path, hint="只读打开，不会写库")}
    {_text("cms_table", "表名", cfg.cms.table, hint="留空自动探测")}
    {_text("cms_window_days", "窗口（天）", cfg.cms.window_days, type_="number")}
    {_check("cms_strict", "CMS 缺口计入异常", cfg.cms.strict)}
  </div>

  <div class="card">
    <h2>通知</h2>
    <label for="notify_type">类型</label>
    <select id="notify_type" name="notify_type">
      <option value="none"{" selected" if cfg.notify.type == "none" else ""}>不通知</option>
      <option value="serverchan"{" selected" if cfg.notify.type == "serverchan" else ""}>Server酱</option>
      <option value="webhook"{" selected" if cfg.notify.type == "webhook" else ""}>通用 Webhook</option>
    </select>
    {_secret("notify_key", "Server酱 SendKey", bool(cfg.notify.key))}
    {_secret("notify_webhook", "Webhook 地址", bool(cfg.notify.webhook_url))}
    {_check("notify_only_changes", "只推新增异常与恢复", cfg.notify.only_changes)}
  </div>

  <div class="card">
    <h2>定时任务</h2>
    <p class="muted">cron 只支持三种：<code>M H * * *</code> 每天、<code>*/N * * * *</code> 每 N 分钟、
    <code>M */H * * *</code> 每 H 小时。改完保存后需重启容器生效。</p>
    <div class="table-wrap"><table>
      <thead><tr><th>任务</th><th>cron</th><th>启用</th></tr></thead>
      <tbody>{''.join(job_rows)}</tbody>
    </table></div>
  </div>

  <div class="card">
    <h2>网页控制台</h2>
    {_check("web_allow_apply", "允许网页触发写操作", cfg.web.allow_apply,
            hint="仍需 dry_run=false，默认关闭")}
    {_text("web_session_hours", "登录有效期（小时）", cfg.web.session_hours, type_="number")}
    {_text("web_max_login_failures", "登录失败上限", cfg.web.max_login_failures, type_="number")}
    {_text("web_lockout_seconds", "锁定时长（秒）", cfg.web.lockout_seconds, type_="number")}
  </div>

  <div class="card">
    <h2>忽略规则</h2>
    <label for="ignore_paths">忽略路径（每行一个）</label>
    <textarea id="ignore_paths" name="ignore_paths" rows="3">{escape(chr(10).join(cfg.ignore.paths))}</textarea>
    <label for="ignore_titles">忽略标题（每行一个）</label>
    <textarea id="ignore_titles" name="ignore_titles" rows="3">{escape(chr(10).join(cfg.ignore.titles))}</textarea>
  </div>

  <div class="row" style="margin-bottom:24px">
    <button class="primary" type="submit">保存配置</button>
    <a class="btn" href="/">取消</a>
  </div>
</form>

<div class="card">
  <h2>修改登录口令</h2>
  <form method="post" action="/config/password">
    {_csrf(csrf)}
    {_text("new_password", "新口令", "", type_="password", hint="至少 8 位")}
    {_text("confirm_password", "再输一次", "", type_="password")}
    <div class="row" style="margin-top:14px"><button type="submit">更新口令</button></div>
  </form>
</div>"""
    return layout("配置", body, active="/config", user="admin", version=version)