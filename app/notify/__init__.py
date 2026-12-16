"""通知：Server酱 / 通用 Webhook。

三条原则：
1. 通知失败绝不影响主流程，只把失败原因写进报告。
2. 默认只推「新增异常」和「已恢复」，持续异常不重复打扰。
3. 所有外发文本先脱敏，Server酱 key 只出现在请求里，不进日志和正文。
"""
from __future__ import annotations

import json
import urllib.parse
from typing import Any

from .. import http

SERVERCHAN = "https://sctapi.ftqq.com/{key}.send"


def _abnormal_count(payload: dict[str, Any]) -> int:
    summary = payload.get("summary", {}) or {}
    return (
        summary.get("missing_strm", 0)
        + summary.get("missing_emby", 0)
        + summary.get("missing_file", 0)
        + summary.get("dir_missing", 0)
        + summary.get("local_unreadable", 0)
        + summary.get("no_episode_parsed", 0)
        + summary.get("cms_missing", 0)
    )


def should_notify(cfg, payload: dict[str, Any]) -> bool:
    if cfg.notify.type == "none":
        return False
    if payload.get("errors"):
        return True
    changes = payload.get("changes", {}) or {}
    if cfg.notify.only_changes and changes.get("has_baseline"):
        return bool(changes.get("new_count") or changes.get("recovered_count"))
    failures = [f for f in payload.get("failures", []) if f.get("category") != "skip"]
    return bool(_abnormal_count(payload) or failures)


def build(cfg, payload: dict[str, Any]) -> tuple[str, str]:
    """生成标题与正文，条目数受 max_items 限制。"""
    summary = payload.get("summary", {}) or {}
    changes = payload.get("changes", {}) or {}
    limit = max(1, cfg.notify.max_items)

    title = f"入库体检：异常 {_abnormal_count(payload)} 条"
    if changes.get("has_baseline"):
        title = (f"入库体检：新增 {changes.get('new_count', 0)} / "
                 f"恢复 {changes.get('recovered_count', 0)}")

    lines = [f"时间：{payload.get('stamp', '')}",
             f"模式：{'演练' if payload.get('dry_run') else '执行'}",
             f"条目 {summary.get('total', 0)}，正常 {summary.get('ok', 0)}，"
             f"本地缺 strm {summary.get('missing_strm', 0)}，"
             f"Emby 缺集 {summary.get('missing_emby', 0)}", ""]

    for entry in (changes.get("new") or [])[:limit]:
        lines.append(f"[新增] {entry.get('title')}：{entry.get('status')}")
    for entry in (changes.get("recovered") or [])[:limit]:
        lines.append(f"[恢复] {entry.get('title')}")

    abnormal = [item for item in payload.get("items", []) if item.get("status") != "ok"]
    if not changes.get("has_baseline"):
        for item in abnormal[:limit]:
            lines.append(f"[异常] {item.get('title') or item.get('key')}：{item.get('status')}")

    failures = [f for f in payload.get("failures", []) if f.get("category") != "skip"]
    if failures:
        lines.append("")
        lines.append(f"整理失败 {len(failures)} 条，前 {min(limit, len(failures))} 条：")
        for failure in failures[:limit]:
            lines.append(f"- {failure.get('title')}（{failure.get('category')}）")

    if payload.get("errors"):
        lines.append("")
        lines.append("本轮错误：")
        for error in payload["errors"][:limit]:
            lines.append(f"- {error}")

    return title, "\n".join(lines)


def _serverchan(cfg, title: str, body: str) -> tuple[bool, str]:
    url = SERVERCHAN.format(key=cfg.notify.key)
    data = urllib.parse.urlencode({"title": title[:100], "desp": body}).encode("utf-8")
    try:
        status, text = http.request(
            url, method="POST", data=data,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=cfg.limits.http_timeout_seconds, retries=0,
        )
    except http.HttpError as exc:
        # 异常信息里已脱敏，不会带出 key
        return False, str(exc)
    if not 200 <= status < 300:
        return False, f"HTTP {status}"
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return True, "已发送（响应非 JSON）"
    code = payload.get("code")
    if code not in (0, "0", None):
        return False, f"Server酱返回 code={code}"
    return True, "已发送"


def _webhook(cfg, title: str, body: str, payload: dict[str, Any]) -> tuple[bool, str]:
    summary = payload.get("summary", {}) or {}
    changes = payload.get("changes", {}) or {}
    data = {
        "title": title,
        "text": body,
        "stamp": payload.get("stamp", ""),
        "dry_run": payload.get("dry_run", True),
        "summary": summary,
        "changes": {
            "new": changes.get("new_count", 0),
            "recovered": changes.get("recovered_count", 0),
            "persistent": changes.get("persistent_count", 0),
        },
        "errors": payload.get("errors", []),
    }
    try:
        status, text = http.request(
            cfg.notify.webhook_url, method="POST",
            data=json.dumps(data, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            timeout=cfg.limits.http_timeout_seconds, retries=0,
        )
    except http.HttpError as exc:
        return False, str(exc)
    if not 200 <= status < 300:
        return False, f"HTTP {status}"
    return True, "已发送"


def send(cfg, payload: dict[str, Any]) -> tuple[bool, str]:
    title, body = build(cfg, payload)
    if cfg.notify.type == "serverchan":
        return _serverchan(cfg, title, body)
    if cfg.notify.type == "webhook":
        return _webhook(cfg, title, body, payload)
    return False, "未配置通知"
