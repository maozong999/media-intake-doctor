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
