---
AIGC:
    Label: "1"
    ContentProducer: 001191440300708461136T1XGW3
    ProduceID: 84146f4a17bbbc720ffa2653ec3b0744_f1b57353f87411f1a94f525400de85a5
    ReservedCode1: 6SExlDkoS268dS/toDa/6YPL5zkBbqmFJZi6TiskcOtcDUUwQ7fCacGNSJb9jkcTM3ikvPe+xW1kJ3JUOkwT9N5ymDCdPkFx1543T9bgxlnISpeWQD5/PLx101OTQyC9l0SAyrCDqSwAJ11rdTZLByvOzsaSS9S3yXk5H6gnWFEgyFvaRj5Tn7yBry0=
    ContentPropagator: 001191440300708461136T1XGW3
    PropagateID: 84146f4a17bbbc720ffa2653ec3b0744_f1b57353f87411f1a94f525400de85a5
    ReservedCode2: 6SExlDkoS268dS/toDa/6YPL5zkBbqmFJZi6TiskcOtcDUUwQ7fCacGNSJb9jkcTM3ikvPe+xW1kJ3JUOkwT9N5ymDCdPkFx1543T9bgxlnISpeWQD5/PLx101OTQyC9l0SAyrCDqSwAJ11rdTZLByvOzsaSS9S3yXk5H6gnWFEgyFvaRj5Tn7yBry0=
---

# 安全策略

## 设计前提

本工具会接触媒体库路径、MoviePilot/Emby 凭据、以及可选的 CMS 数据库（只读）。因此安全默认值一律朝「不破坏、不泄露」方向设：

- 默认 `dry_run = true`，不传 `--apply` 不会发出任何写请求
- 媒体库以 `:ro` 挂载，容器物理上无法改动媒体文件
- 容器以非 root（UID 10001）运行，`cap_drop: ALL`，`no-new-privileges`
- 根文件系统 `read_only: true`，仅 `/config` 与 `/tmp` 可写
- 镜像内不含任何配置文件与凭据
- 日志对 `token=`、`api_key=`、`Authorization`、`Bearer`、Server酱 `SCT` 前缀做脱敏
- 不实现 115 目录巡检：配置里写 `p115.enabled = true` 会直接启动失败，避免误触第三方风控
- CMS 数据库以 `mode=ro` 只读打开，不写库、不改表
- 通知默认只推「新增异常」与「已恢复」，持续异常不重复打扰

## 网页控制台

网页控制台默认关闭，开启后它就是一个能改配置、能触发任务的入口，按「公网可访问」的标准做防护：

- 未设置口令时 `web.enabled = true` 会直接启动失败，不存在「无口令管理界面」
- 口令只存 PBKDF2-SHA256（24 万次迭代，随机盐），校验用 `hmac.compare_digest`
- 会话为 HMAC-SHA256 签名 Cookie，`HttpOnly`、`SameSite=Lax`，反代 HTTPS 下加 `Secure`；签名密钥落盘 600 权限
- 所有 POST 校验 CSRF token；请求体上限 256KB
- 同 IP 连续失败指数退避锁定（默认 5 次 / 5 分钟），未配置口令时也走一次哈希，避免响应时间泄露
- 响应头：CSP `default-src 'none'`、`X-Frame-Options: DENY`、`X-Content-Type-Options: nosniff`、`Referrer-Policy: no-referrer`、`Cache-Control: no-store`
- 页面零 JavaScript，全部服务端渲染，所有动态内容先 HTML 转义；报告文件读取限定在报告目录内，拒绝路径穿越
- 配置保存先写临时文件并完整校验，通过后才原子替换；密钥字段留空表示保持不变，不会因保存表单被清空
- 网页触发任务默认只读，只有 `web.allow_apply = true` 且 `dry_run = false` 才允许写操作

部署建议：

- 只监听内网或 `127.0.0.1`，对外用 Nginx/Caddy 反代并启用 HTTPS
- 不要把 8080 直接映射到公网；如需公网访问，在反代层再加一层认证或 IP 白名单
- 口令不要与其它服务复用；怀疑泄露时用 `--set-password` 重新生成哈希并重启

## 报告漏洞

请**不要**在公开 issue 中提交以下内容：

- 真实凭据、Cookie、Token
- 内网 IP、域名、端口映射
- 完整日志（可能含媒体库路径）

推荐方式：使用 GitHub 的 Private vulnerability reporting（仓库 Security 标签页 → Report a vulnerability），或在 issue 中只描述问题机理，用脱敏后的最小复现。

## 支持范围

只维护最新 release 分支。旧版本的安全问题会要求先升级。

## 使用者责任

- 凭据请通过环境变量或 `config.toml`（权限 600）提供，不要写进 compose 文件后提交到公开仓库
- 不要把 `/config` 目录提交到 Git（`.gitignore` 已覆盖）
- 开启 `--apply` 前，先跑一轮 `--once` 确认报告符合预期
- 本工具只做体检与受控刷新，不自动补建 strm、不自动重试整理失败、不删除任何文件
*（内容由AI生成，仅供参考）*
