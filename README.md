# media-intake-doctor

媒体入库体检工具。核对 **MoviePilot 整理记录 → 本地 strm → Emby 剧集** 三层是否一致，把「整理说成功了，但 Emby 里看不到」这类问题在第二天早上就暴露出来。

面向自建媒体库（MoviePilot + cloud-media-sync + Emby）的社区工具，**默认只读**，写操作必须显式开启。

## 它解决什么问题

MoviePilot 的整理记录显示成功，不代表链路真的通了。常见断点：

| 断点 | 表现 | 本工具如何发现 |
| --- | --- | --- |
| strm 没生成 | 目录在，文件缺 | 按记录里的 dest 目录扫本地文件 |
| Emby 没扫到 | 文件在，Emby 无此集 | 按剧集 Path 前缀匹配 + 季集号比对 |
| 目录整体丢失 | dest 目录不存在 | 目录存在性检查 |
| 元数据没生效 | 有 nfo，Emby 里标题是占位符 | 近 N 天入库条目字段体检 |
| 失败记录被误判 | overwrite 跳过被算失败 | 按 errmsg 分类，幂等跳过不计失败 |
| 路径没对上 | 记录不在任何媒体库根下 | 计入 `out_of_scope`，不再静默丢弃 |

## 三层核对逻辑

```
MoviePilot transferhistory（近 N 天 status=成功）
        │  取 dest 目录绝对路径作为唯一标识
        ▼
本地文件系统（library_roots 下扫 .strm/.mkv/.mp4…）
        │  解析季集号，与记录里的 seasons/episodes 比对
        ▼
Emby API（/Items 分页按 Path 前缀匹配剧集，读 Episode 季集号）
        │
        ▼
报告 + 待办清单 + 可选通知（仅新增异常与恢复时推送）
```

设计上的几个取舍：

- **用 dest 目录绝对路径做唯一标识**，不用剧名。剧名会因季、年份、别名错配。
- **解析不出季集号就跳过并标注**，不猜。
- **本地缺 strm 优先于 Emby 缺集**，因为前者是根因。
- **电影走 Movie 分支**，不套剧集逻辑，避免把电影误报成「缺集」。
- **Emby 没比对就显式标 `emby_skipped`**，绝不把「没查」显示成「正常」。
- **元数据分两类**：nfo 有内容但 Emby 未生效（可刷新）、源数据本身缺失（刷新无效，只报告）。

## 安全设计

这是本项目的首要原则。所有默认值都朝「不破坏」的方向设。

| 措施 | 说明 |
| --- | --- |
| 默认 dry-run | 不传 `--apply` 就只出报告，不发任何写请求 |
| 媒体库只读挂载 | compose 示例里 `/media:ro`，容器物理上无法改动媒体文件 |
| 非 root 运行 | 镜像内 UID/GID 10001，`cap_drop: ALL`，`no-new-privileges` |
| 根文件系统只读 | compose 里 `read_only: true`，仅 `/config` 与 `/tmp` 可写 |
| 凭据零残留 | 镜像不含任何配置；凭据走环境变量；日志与通知正文自动脱敏 |
| 不实现 115 巡检 | 目录巡检会显著增加风控风险，配置里写 `p115.enabled=true` 会直接启动失败 |
| 写操作限额 | 单轮刷新剧集数、单轮总超时、单条提醒次数都有上限 |
| 任务锁 | 文件锁防止重叠执行，避免并发打爆 Emby |
| 幂等跳过不计失败 | `overwrite` 阶段的「源文件与目标相同，已跳过」不算异常 |
| 通知去重 | 只推新增异常与恢复项，持续异常不重复打扰 |

日志脱敏覆盖 `token=`、`api_key=`、`Authorization`、`Bearer`、Server酱 `SCT` 前缀，以及 URL path 里的长密钥片段。

## 快速开始

### 先看演示，不配置任何服务

```bash
docker run --rm --tmpfs /tmp:size=16m fengshuming/media-intake-doctor:latest --demo
```

`--demo` 用内置假数据在临时目录跑完整核对链路，打印一份真实格式的报告，跑完即删，不连任何服务、不发通知。用来确认镜像能跑、报告长什么样。

### 镜像来源

镜像由 GitHub Actions 在打 `v*` 标签时自动构建，同时推送到 Docker Hub 与 GitHub Container Registry，均提供 `linux/amd64` 与 `linux/arm64`。

Docker Hub（推荐，国内拉取更稳）：

```bash
docker pull fengshuming/media-intake-doctor:latest
```

GitHub Container Registry：

```bash
docker pull ghcr.io/maozong999/media-intake-doctor:latest
```

标签规则：`latest`、`0.3.1`、`0.3`、`sha-xxxxxxx`。

### docker compose（推荐）

```bash
git clone https://github.com/maozong999/media-intake-doctor.git
cd media-intake-doctor
mkdir -p config
cp config.example.toml config/config.toml
# 编辑 config/config.toml，或改用环境变量注入凭据
sudo chown -R 10001:10001 config
docker compose up -d
docker compose logs -f
```

### docker run

```bash
docker run -d --name intake-doctor \
  --restart unless-stopped \
  --init \
  --user 10001:10001 \
  --read-only \
  --tmpfs /tmp:size=16m \
  --security-opt no-new-privileges:true \
  --cap-drop ALL \
  -e TZ=Asia/Shanghai \
  -e MPL_URL=http://moviepilot:3000 \
  -e MPL_TOKEN=your_token \
  -e EMBY_URL=http://emby:8096 \
  -e EMBY_TOKEN=your_token \
  -v /path/to/your/library:/media:ro \
  -v $(pwd)/config:/config \
  --tmpfs /tmp:size=16m \
  fengshuming/media-intake-doctor:latest --daemon
```

### 目录权限

容器以 UID/GID `10001` 运行，媒体库只需**可读**，不需要可写：

```bash
# 媒体库：保证 10001 能读（755 即可，不要为了省事给 777）
sudo chmod -R a+rX /path/to/your/library

# 配置目录：需要可写，用于落报告和状态
sudo chown -R 10001:10001 ./config
```

如果媒体库在群晖/飞牛等 NAS 上，注意上级目录也要有 `x` 权限，否则容器内会报 `Permission denied`。

### 先自检，再跑一轮

```bash
# 只检查配置、cron、目录权限、服务连通性，不写任何数据
docker exec intake-doctor python -m app.main --check

# 跑一轮（仍是只读）
docker exec intake-doctor python -m app.main --once

# 确认报告无误后，才允许写操作
docker exec intake-doctor python -m app.main --once --apply

# 健康检查：最近一次运行是否成功且未过期
docker exec intake-doctor python -m app.main --health
```

## 网页控制台（可选）

镜像内置一个零依赖的网页控制台，**默认关闭**。开启后可以看概览、翻报告、改配置、手动跑任务，不用再 `docker exec`。

公开部署前必须做两件事：设置口令、放在反向代理后面。

```bash
# 1. 生成口令哈希（不会把明文写进配置）
docker run --rm fengshuming/media-intake-doctor:latest --set-password '你的口令'

# 2. 写进 config.toml
[web]
enabled = true
bind = "0.0.0.0"
port = 8080
password_hash = "pbkdf2_sha256$240000$..."
allow_apply = false
```

也可以只给环境变量，容器启动时即时哈希、不落盘：

```bash
-e INTAKE_WEB_ENABLED=true -e INTAKE_WEB_PASSWORD='你的口令'
```

页面：

| 路径 | 内容 |
| --- | --- |
| `/` | 概览：最近体检、异常条目、strm 缺口、重复季目录、任务节奏 |
| `/reports` | 报告列表，按任务分类，可在线看 Markdown |
| `/jobs` | 定时任务表：节奏、下次、上次结果，可立即运行 / 停用启用 |
| `/config` | 配置表单：媒体库、MoviePilot、Emby、CMS、通知、任务、忽略规则、改口令 |

安全措施：

- 口令只存 PBKDF2-SHA256 哈希（24 万次迭代），校验用 `hmac.compare_digest`
- 会话是 HMAC 签名 Cookie，`HttpOnly` + `SameSite=Lax`，反代 HTTPS 下自动加 `Secure`
- 所有写操作校验 CSRF token；请求体上限 256KB
- 同 IP 连续失败按指数退避锁定，默认 5 次锁 5 分钟
- 响应头带 CSP（`default-src 'none'`）、`X-Frame-Options: DENY`、`no-store`
- 配置保存先写临时文件并完整校验，通过后才原子替换，失败不留半截配置
- 网页触发任务默认只读：只有 `web.allow_apply=true` 且 `dry_run=false` 才允许写操作
- 页面零 JavaScript，全部服务端渲染，动态内容先 HTML 转义

## 内置定时任务

一个容器可以跑多个任务，各自独立节奏，互不阻塞（单工作线程串行执行，避免同时打爆 Emby）。

| 任务 | 做什么 | 写操作 |
| --- | --- | --- |
| `intake` | 入库体检：MoviePilot → 本地 strm → Emby | 仅 `--apply` 时刷新元数据 |
| `metadata` | Emby 元数据新鲜度检查 | 只读 |
| `cms` | CMS 增量记录与本地文件核对 | 只读 |
| `strm_gap` | strm 缺口巡检（按 MoviePilot 记录对本地） | 只读 |
| `season_dup` | 重复季目录巡检（`Season 1` / `S01` / `第1季`） | 只读，不删任何目录 |

```toml
[[jobs]]
name = "intake"
schedule = "10 7 * * *"
enabled = true

[[jobs]]
name = "strm_gap"
schedule = "40 7 * * *"
enabled = true
```

不写 `[[jobs]]` 时，顶层 `schedule` 会被当成一个 `intake` 任务，0.2.x 配置可直接升级。

刻意**没有**内置的能力：115 目录巡检、自动删除重复目录、自动补建 strm。前两个会带来风控与不可逆风险，第三个需要跨容器调用，都留给宿主机侧自行处理。

## 配置

配置文件默认 `/config/config.toml`，完整示例见 [config.example.toml](config.example.toml)。

关键项：

| 配置 | 默认 | 说明 |
| --- | --- | --- |
| `schedule` | `10 7 * * *` | 执行时刻，只支持 `M H * * *`、`*/N * * * *`、`M */H * * *` |
| `library_root` | `/media` | 媒体库根目录，必须与 MoviePilot 的 dest 路径前缀一致 |
| `library_roots` | `[]` | 多个媒体库根目录；配置后覆盖 `library_root` |
| `window_days` | `2` | 入库核对窗口 |
| `metadata_window_days` | `7` | 元数据检测窗口 |
| `dry_run` | `true` | 只读开关 |
| `limits.refresh_series_per_run` | `10` | 单轮最多刷新剧集数 |
| `limits.total_timeout_minutes` | `20` | 单轮总超时，到点不再发起新请求 |
| `limits.emby_workers` | `4` | 拉取 Emby 分集的并发数，1~16 |
| `cms.strict` | `false` | CMS 孤儿记录是否计入异常 |
| `notify.only_changes` | `true` | 只推新增异常与恢复项 |
| `ignore.paths` / `ignore.titles` | `[]` | 长期异常静音 |
| `[[jobs]]` | 无 | 多任务配置；不写则顶层 `schedule` 作为单个 `intake` 任务 |
| `web.enabled` | `false` | 网页控制台开关，开启必须配口令 |
| `web.allow_apply` | `false` | 网页是否允许触发写操作 |

### 环境变量

环境变量优先级高于配置文件，推荐用它注入凭据。

| 变量 | 对应配置 |
| --- | --- |
| `INTAKE_DRY_RUN` | `dry_run` |
| `INTAKE_SCHEDULE` | `schedule` |
| `INTAKE_LIBRARY_ROOT` | `library_root` |
| `INTAKE_LIBRARY_ROOTS` | `library_roots`（逗号分隔） |
| `INTAKE_TZ_OFFSET` | 时区偏移小时数，默认 `8`，支持 `5.5` 这类半小时时区 |
| `MPL_URL` / `MPL_TOKEN` / `MPL_SQLITE` | `[moviepilot]` |
| `EMBY_URL` / `EMBY_TOKEN` | `[emby]` |
| `CMS_ENABLED` / `CMS_SQLITE` | `[cms]` |
| `NOTIFY_TYPE` / `NOTIFY_KEY` / `NOTIFY_WEBHOOK` | `[notify]` |
| `INTAKE_WEB_ENABLED` / `INTAKE_WEB_BIND` / `INTAKE_WEB_PORT` | `[web]` |
| `INTAKE_WEB_PASSWORD` | 网页口令明文，启动时即时哈希，不落盘 |
| `INTAKE_WEB_ALLOW_APPLY` | `web.allow_apply` |

## 报告

每轮生成 `report-<时间戳>.json` 与 `.md`，并更新 `latest.json` / `latest.md`，默认保留 30 天；同时生成 `todo-<时间戳>.md` 人工待办清单。

报告包含：条目统计、与上轮对比（新增 / 恢复 / 持续 / 消失）、入库异常明细、整理失败分类、元数据新鲜度、本轮刷新记录、本轮错误、配置摘要。

```markdown
## 入库异常（1 条）

| 标题 | 类型 | 状态 | 缺集 | 说明 |
| --- | --- | --- | --- | --- |
| 示例剧 | 剧集 | missing_strm | S01E03 | 本地缺 1 集 |
```

通知只在有新增异常、恢复项、或本轮错误时发送；全绿不打扰。

## 实现说明

- **零第三方依赖**：只用 Python 3.12 标准库，镜像约 50MB，不含 pip 包、不含 tzdata。
- **时区可配**：默认 UTC+8，由 `app/clock.py` 计算，不依赖容器系统时区；海外用户可设 `INTAKE_TZ_OFFSET`。
- **HTTP 客户端自实现**：统一超时、GET 有限重试、POST 不自动重试，异常信息不泄露查询串与 path 密钥。
- **Emby 分页拉取**：`/Items` 按 `StartIndex/Limit` 分页，大库不会一次拉全量超时；只对匹配到的剧拉分集，并按 `emby_workers` 并发。
- **MoviePilot 翻页提前收敛**：记录按时间倒序，翻到早于窗口的页就停，不会为了 2 天窗口翻 20 页。
- **状态文件原子写**：`os.replace` + 600 权限，避免断电产生半截 JSON。
- **健康检查看业务**：`--health` 判断最近一次运行是否成功且未超过 2 个调度周期，调度卡死会变 unhealthy；只开巡检任务时改看调度器里最近一次任务结果。
- **网页零依赖**：`http.server` + 手写模板，不引入 Flask/FastAPI，镜像体积不变。

## 已知限制

- **MoviePilot 版本兼容**：优先走 `/api/v1/history/transfer`，失败时降级只读 sqlite。两者结构都可能随版本变化，遇到不兼容请提 issue 并附版本号。
- **Emby 匹配依赖 Path 前缀**：如果 Emby 库路径与 MoviePilot dest 路径不一致（例如容器内挂载点不同），会全部判为「Emby 未收录」。请确保两边路径一致。
- **不自动补建 strm**：只报告，不调用 cloud-media-sync 补建。补建涉及跨容器调用，放在后续版本。
- **不自动重试失败记录**：MoviePilot 没有通用的单条重试接口，本工具只做分类与待办收敛，不假装能重试。
- **不支持 115 目录巡检**：会显著增加风控风险，镜像内不实现，请在宿主机侧处理。
- **cron 只支持三种写法**：其他写法启动即报错，不做模糊解析。

## 免责声明

本项目仅用于自建媒体库的**状态核对**，不提供、不下载、不分发任何影视内容。使用者需自行确保所管理内容的来源合法，并自行承担使用风险。作者不对因使用本工具导致的任何数据丢失、服务异常或账号风控负责。

## 许可证

[MIT](LICENSE)