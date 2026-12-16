---
AIGC:
    Label: "1"
    ContentProducer: 001191440300708461136T1XGW3
    ProduceID: 84146f4a17bbbc720ffa2653ec3b0744_86d3a1fff89711f181d1525400cd780f
    ReservedCode1: kiOPxIGvKomiSDd8z2BpCbTbim3/tqiwB+X7xiarNYJchd4dwMScTDCQ5p3B9+Ffq1SrHWl96y4Vk0c4/+yD7Hax/ID8/dZvX+VWtfPG+ergvwSas4lYmLXPlw2/MMeWJIlKhDQohWaq4OMNhnjrcTA2iqW72nP2w5YVcprdJnAxafPFuIwWkBK5Td0=
    ContentPropagator: 001191440300708461136T1XGW3
    PropagateID: 84146f4a17bbbc720ffa2653ec3b0744_86d3a1fff89711f181d1525400cd780f
    ReservedCode2: kiOPxIGvKomiSDd8z2BpCbTbim3/tqiwB+X7xiarNYJchd4dwMScTDCQ5p3B9+Ffq1SrHWl96y4Vk0c4/+yD7Hax/ID8/dZvX+VWtfPG+ergvwSas4lYmLXPlw2/MMeWJIlKhDQohWaq4OMNhnjrcTA2iqW72nP2w5YVcprdJnAxafPFuIwWkBK5Td0=
---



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

## 三层核对逻辑

```
MoviePilot transferhistory（近 N 天 status=成功）
        │  取 dest 目录绝对路径作为唯一标识
        ▼
本地文件系统（library_root 下扫 .strm/.mkv/.mp4…）
        │  解析季集号，与记录里的 seasons/episodes 比对
        ▼
Emby API（/Items 按 Path 前缀匹配剧集，读 Episode 季集号）
        │
        ▼
报告 + 可选通知（仅异常时推送）
```

设计上的几个取舍：

- **用 dest 目录绝对路径做唯一标识**，不用剧名。剧名会因季、年份、别名错配。
- **解析不出季集号就跳过并标注**，不猜。
- **本地缺 strm 优先于 Emby 缺集**，因为前者是根因。
- **元数据分两类**：nfo 有内容但 Emby 未生效（可刷新）、源数据本身缺失（刷新无效，只报告）。

## 安全设计

这是本项目的首要原则。所有默认值都朝「不破坏」的方向设。

| 措施 | 说明 |
| --- | --- |
| 默认 dry-run | 不传 `--apply` 就只出报告，不发任何写请求 |
| 媒体库只读挂载 | compose 示例里 `/media:ro`，容器物理上无法改动媒体文件 |
| 非 root 运行 | 镜像内 UID/GID 10001，`cap_drop: ALL`，`no-new-privileges` |
| 根文件系统只读 | compose 里 `read_only: true`，仅 `/config` 与 `/tmp` 可写 |
| 凭据零残留 | 镜像不含任何配置；凭据走环境变量；日志自动脱敏 |
| 115 默认关闭 | 目录巡检会显著增加风控风险，需手动开启并限速 |
| 写操作限额 | 单轮刷新剧集数、列目录数、重试次数都有上限 |
| 任务锁 | 文件锁防止重叠执行，避免并发打爆 Emby |
| 幂等跳过不计失败 | `overwrite` 阶段的「源文件与目标相同，已跳过」不算异常 |

日志脱敏覆盖 `token=`、`api_key=`、`Authorization`、`Bearer`、Server酱 `SCT` 前缀，即使调用方误把凭据拼进日志也不会原样落盘。

## 快速开始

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

标签规则：`latest`、`0.1.1`、`0.1`、`sha-xxxxxxx`。GHCR 首次发布后需在 GitHub 仓库的 Packages 页面把该包可见性改为 Public，否则匿名 `docker pull` 会 401；Docker Hub 仓库为 Public，无需额外设置。

### docker compose（推荐）

```bash
git clone https://github.com/maozong999/media-intake-doctor.git
cd media-intake-doctor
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
  --user 10001:10001 \
  --read-only \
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
  ghcr.io/maozong999/media-intake-doctor:latest --daemon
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
# 只检查配置、连通性、目录权限，不写任何数据
docker exec intake-doctor python -m app.main --check

# 跑一轮（仍是只读）
docker exec intake-doctor python -m app.main --once

# 确认报告无误后，才允许写操作
docker exec intake-doctor python -m app.main --once --apply
```

## 配置

配置文件默认 `/config/config.toml`，完整示例见 [config.example.toml](config.example.toml)。

关键项：

| 配置 | 默认 | 说明 |
| --- | --- | --- |
| `schedule` | `10 7 * * *` | 每天执行时刻，仅支持「分 时 * * *」或「*/N * * * *」 |
| `library_root` | `/media` | 媒体库根目录，必须与 MoviePilot 的 dest 路径前缀一致 |
| `window_days` | `2` | 入库核对窗口 |
| `metadata_window_days` | `7` | 元数据检测窗口 |
| `dry_run` | `true` | 只读开关 |
| `limits.refresh_series_per_run` | `10` | 单轮最多刷新剧集数 |
| `p115.enabled` | `false` | 115 目录巡检，默认关闭 |

### 环境变量

环境变量优先级高于配置文件，推荐用它注入凭据。

| 变量 | 对应配置 |
| --- | --- |
| `INTAKE_DRY_RUN` | `dry_run` |
| `INTAKE_SCHEDULE` | `schedule` |
| `INTAKE_LIBRARY_ROOT` | `library_root` |
| `MPL_URL` / `MPL_TOKEN` / `MPL_SQLITE` | `[moviepilot]` |
| `EMBY_URL` / `EMBY_TOKEN` / `EMBY_USER_ID` | `[emby]` |
| `CMS_ENABLED` / `CMS_SQLITE` | `[cms]` |
| `P115_ENABLED` / `P115_COOKIE_FILE` | `[p115]` |
| `NOTIFY_TYPE` / `NOTIFY_KEY` / `NOTIFY_WEBHOOK` | `[notify]` |

## 报告

每轮生成 `intake-<时间戳>.json` 与 `.md`，并更新 `latest.json` / `latest.md`，默认保留 30 天。

```markdown
## 一、入库核对

| 指标 | 数量 |
| --- | --- |
| 待核对条目 | 12 |
| 正常 | 10 |
| 本地缺 strm | 1 |
| Emby 缺集 | 1 |
| 目录不存在 | 0 |

### 异常明细

| 标题 | 状态 | 缺本地 | 缺 Emby | 说明 |
| --- | --- | --- | --- | --- |
| 某剧 | missing_strm | S01E04 | S01E03, S01E04 | 本地缺 1 集 |
```

通知只在有异常、有自动修复、或有待人工处理时发送；全绿不打扰。

## 实现说明

- **零第三方依赖**：只用 Python 3.12 标准库，镜像约 50MB，不含 pip 包、不含 tzdata。
- **时间固定 UTC+8**：由 `app/clock.py` 计算，不依赖容器系统时区，跨环境行为一致。
- **HTTP 客户端自实现**：统一超时、GET 有限重试、POST 不自动重试，异常信息不泄露查询串。
- **状态文件原子写**：`os.replace` + 固定权限，避免断电产生半截 JSON。

## 已知限制

- **MoviePilot 版本兼容**：优先走 `/api/v1/history/transfer`，失败时降级只读 sqlite。两者结构都可能随版本变化，遇到不兼容请提 issue 并附版本号。
- **Emby 匹配依赖 Path 前缀**：如果 Emby 库路径与 MoviePilot dest 路径不一致（例如容器内挂载点不同），会全部判为「Emby 未收录」。请确保两边路径一致。
- **不自动补建 strm**：v0.1 只报告，不调用 cloud-media-sync 补建。补建涉及跨容器调用，放在后续版本。
- **不自动重试失败记录**：只做分类和预算统计，重试需人工确认后开启。
- **115 巡检默认关闭**：开启后按 `interval_seconds` 串行限速，仍可能触发风控，风险自负。

## 免责声明

本项目仅用于自建媒体库的**状态核对**，不提供、不下载、不分发任何影视内容。使用者需自行确保所管理内容的来源合法，并自行承担使用风险。作者不对因使用本工具导致的任何数据丢失、服务异常或账号风控负责。

## 许可证

[MIT](LICENSE)
*（内容由AI生成，仅供参考）*
*（内容由AI生成，仅供参考）*
