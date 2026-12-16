"""网页渲染：极简 Markdown → HTML + 统一页面骨架。

为什么不用模板引擎：镜像要零第三方依赖，且页面结构固定。
所有动态内容先 html.escape 再拼标签，Markdown 渲染器只认报告里真实出现的
语法（标题、列表、表格、代码块、粗体、行内代码、链接），不做通用解析，
避免把用户数据里的尖括号当标签执行。
"""
from __future__ import annotations

import html
import re

_INLINE_CODE = re.compile(r"`([^`]+)`")
_BOLD = re.compile(r"\*\*([^*]+)\*\*")
_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")


def escape(text: object) -> str:
    return html.escape(str(text if text is not None else ""), quote=True)


def _inline(text: str) -> str:
    """输入必须是已转义文本；只加标签，不再引入原始 HTML。"""
    text = _INLINE_CODE.sub(lambda m: f"<code>{m.group(1)}</code>", text)
    text = _BOLD.sub(lambda m: f"<strong>{m.group(1)}</strong>", text)
    text = _LINK.sub(
        lambda m: f'<a href="{m.group(2)}" rel="noopener noreferrer" target="_blank">{m.group(1)}</a>',
        text,
    )
    return text


def _table(rows: list[str]) -> str:
    cells = [[cell.strip() for cell in row.strip().strip("|").split("|")] for row in rows]
    if len(cells) < 2:
        return ""
    head, body = cells[0], cells[2:] if len(cells) > 2 else []
    parts = ["<div class=\"table-wrap\"><table><thead><tr>"]
    parts.extend(f"<th>{_inline(escape(cell))}</th>" for cell in head)
    parts.append("</tr></thead><tbody>")
    for row in body:
        parts.append("<tr>")
        for index in range(len(head)):
            value = row[index] if index < len(row) else ""
            parts.append(f"<td>{_inline(escape(value))}</td>")
        parts.append("</tr>")
    parts.append("</tbody></table></div>")
    return "".join(parts)


def md_to_html(text: str) -> str:
    lines = str(text or "").splitlines()
    out: list[str] = []
    index = 0
    in_code = False
    code_buffer: list[str] = []
    in_list = False

    def close_list() -> None:
        nonlocal in_list
        if in_list:
            out.append("</ul>")
            in_list = False

    while index < len(lines):
        line = lines[index]
        stripped = line.strip()

        if stripped.startswith("```"):
            if in_code:
                out.append("<pre><code>" + escape("\n".join(code_buffer)) + "</code></pre>")
                code_buffer = []
                in_code = False
            else:
                close_list()
                in_code = True
            index += 1
            continue

        if in_code:
            code_buffer.append(line)
            index += 1
            continue

        if not stripped:
            close_list()
            index += 1
            continue

        if stripped.startswith("|"):
            close_list()
            block: list[str] = []
            while index < len(lines) and lines[index].strip().startswith("|"):
                block.append(lines[index])
                index += 1
            out.append(_table(block))
            continue

        heading = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if heading:
            close_list()
            level = len(heading.group(1))
            out.append(f"<h{level}>{_inline(escape(heading.group(2)))}</h{level}>")
            index += 1
            continue

        if stripped in {"---", "***"}:
            close_list()
            out.append("<hr>")
            index += 1
            continue

        item = re.match(r"^[-*]\s+(.*)$", stripped)
        if item:
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{_inline(escape(item.group(1)))}</li>")
            index += 1
            continue

        close_list()
        out.append(f"<p>{_inline(escape(stripped))}</p>")
        index += 1

    if in_code and code_buffer:
        out.append("<pre><code>" + escape("\n".join(code_buffer)) + "</code></pre>")
    close_list()
    return "\n".join(part for part in out if part)


CSS = """
:root{--bg:#0f1115;--panel:#171a21;--line:#262b36;--text:#e6e9ef;--muted:#98a2b3;
--ok:#3fb950;--warn:#d29922;--bad:#f85149;--accent:#4c8dff}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);
font:15px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
a{color:var(--accent);text-decoration:none}
a:hover{text-decoration:underline}
header{display:flex;flex-wrap:wrap;gap:12px;align-items:center;justify-content:space-between;
padding:14px 20px;background:var(--panel);border-bottom:1px solid var(--line);position:sticky;top:0;z-index:5}
.brand{font-weight:600;letter-spacing:.3px}
.brand small{color:var(--muted);font-weight:400;margin-left:8px}
nav{display:flex;flex-wrap:wrap;gap:6px}
nav a{padding:6px 12px;border-radius:8px;color:var(--muted)}
nav a:hover{background:#1f2430;color:var(--text);text-decoration:none}
nav a.active{background:#22304d;color:#cfe0ff}
main{max-width:1080px;margin:0 auto;padding:22px 20px 60px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:18px;margin-bottom:16px}
.card h2{margin:0 0 12px;font-size:16px;font-weight:600}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}
.stat{background:#12151c;border:1px solid var(--line);border-radius:10px;padding:12px}
.stat .k{color:var(--muted);font-size:12px}
.stat .v{font-size:22px;font-weight:600;margin-top:4px}
.stat.ok .v{color:var(--ok)}.stat.warn .v{color:var(--warn)}.stat.bad .v{color:var(--bad)}
table{width:100%;border-collapse:collapse;font-size:14px}
th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--muted);font-weight:500;white-space:nowrap}
.table-wrap{overflow-x:auto}
code{background:#0b0e13;border:1px solid var(--line);border-radius:5px;padding:1px 5px;font-size:13px}
pre{background:#0b0e13;border:1px solid var(--line);border-radius:10px;padding:14px;overflow:auto}
pre code{border:0;padding:0;background:none}
label{display:block;margin:12px 0 6px;color:var(--muted);font-size:13px}
input[type=text],input[type=password],input[type=number],select,textarea{
width:100%;padding:9px 11px;background:#0b0e13;border:1px solid var(--line);border-radius:8px;
color:var(--text);font:inherit}
input:focus,select:focus,textarea:focus{outline:2px solid #2b4a80;border-color:#2b4a80}
button,.btn{display:inline-block;padding:9px 16px;border-radius:8px;border:1px solid var(--line);
background:#1f2430;color:var(--text);font:inherit;cursor:pointer}
button:hover,.btn:hover{background:#28303f;text-decoration:none}
button.primary{background:#2f5fd0;border-color:#2f5fd0;color:#fff}
button.primary:hover{background:#3a6ce0}
button.danger{background:#3a1d1f;border-color:#5c2a2d;color:#ffb4ae}
.row{display:flex;flex-wrap:wrap;gap:10px;align-items:center}
.muted{color:var(--muted)}
.tag{display:inline-block;padding:2px 8px;border-radius:999px;font-size:12px;border:1px solid var(--line)}
.tag.ok{color:var(--ok);border-color:#1f4d2b}.tag.bad{color:var(--bad);border-color:#5c2a2d}
.tag.warn{color:var(--warn);border-color:#5a4415}
.flash{padding:10px 14px;border-radius:10px;margin-bottom:14px;border:1px solid}
.flash.ok{background:#12251a;border-color:#1f4d2b;color:#9be3a8}
.flash.bad{background:#2a1416;border-color:#5c2a2d;color:#ffb4ae}
.login{max-width:380px;margin:12vh auto;padding:26px}
.login h1{font-size:20px;margin:0 0 6px}
footer{color:var(--muted);font-size:12px;text-align:center;padding:20px}
@media(max-width:600px){main{padding:16px 12px 40px}.card{padding:14px}}
"""

NAV = (
    ("/", "概览"),
    ("/reports", "报告"),
    ("/jobs", "定时任务"),
    ("/config", "配置"),
)


def layout(title: str, body: str, *, active: str = "", user: str = "", version: str = "") -> str:
    active_attr = ' class="active"'
    links = "".join(
        f'<a href="{href}"{active_attr if href == active else ""}>{escape(label)}</a>'
        for href, label in NAV
    )
    logout = (
        '<form method="post" action="/logout" style="margin:0">'
        '<button type="submit">退出</button></form>'
        if user else ""
    )
    return f"""<!doctype html>
<html lang="zh-CN"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>{escape(title)} · 媒体入库体检</title>
<style>{CSS}</style>
</head><body>
<header>
  <div class="brand">媒体入库体检 <small>v{escape(version)}</small></div>
  <nav>{links}</nav>
  <div class="row">{logout}</div>
</header>
<main>{body}</main>
<footer>media-intake-doctor · 只读优先 · 默认演练</footer>
</body></html>"""


def login_page(*, error: str = "", locked: int = 0, version: str = "") -> str:
    message = ""
    if locked:
        message = f'<div class="flash bad">尝试过于频繁，请 {locked} 秒后再试</div>'
    elif error:
        message = f'<div class="flash bad">{escape(error)}</div>'
    body = f"""
<div class="card login">
  <h1>登录控制台</h1>
  <p class="muted">请输入管理口令。口令只以哈希形式保存在配置里。</p>
  {message}
  <form method="post" action="/login">
    <label for="password">口令</label>
    <input id="password" name="password" type="password" autocomplete="current-password"
           autofocus required>
    <div class="row" style="margin-top:16px">
      <button class="primary" type="submit">登录</button>
    </div>
  </form>
</div>"""
    return layout("登录", body, version=version)