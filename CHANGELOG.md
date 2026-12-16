# 更新日志

## 0.1.2

### 发布

- 镜像同时推送到 Docker Hub 与 GHCR
- Docker Hub 镜像：`fengshuming/media-intake-doctor`（Public，国内拉取更稳）
- GHCR 镜像：`ghcr.io/maozong999/media-intake-doctor`
- 两处均提供 `linux/amd64`、`linux/arm64`
- README 镜像来源章节改为 Docker Hub 优先

## 0.1.1

### 发布

- 新增 `.github/workflows/release.yml`：打 `v*` 标签时自动构建并推送 GHCR
- 多架构镜像：`linux/amd64`、`linux/arm64`
- 标签规则：`latest`、`0.1.1`、`0.1`、`sha-xxxxxxx`
- 构建缓存使用 GitHub Actions cache（`type=gha`）
- 镜像地址统一为 `ghcr.io/maozong999/media-intake-doctor`

## 0.1.0

首个可用版本，定位为「只读体检 + 可选受控刷新」。

### 功能

- 三层核对：MoviePilot transferhistory → 本地 strm/视频文件 → Emby Episode
- 以 dest 目录绝对路径为唯一标识，避免剧名错配
- 季集号解析支持 `S01E02`、`S01E02E03`、`S01E02-E04`、`1x07`、`EP12`、`第05集`
- 元数据新鲜度检测：区分「nfo 有内容但 Emby 未生效」与「源数据缺失」
- 失败记录分类：skip / permanent / transient / unknown，`overwrite` 幂等跳过不计失败
- 重试预算：每条每天 1 次、累计 3 次，状态落盘
- 报告：JSON + Markdown，保留 `latest.*`，按天数清理
- 通知：Server酱、通用 Webhook，仅异常时推送
- 调度：内置 cron（`M H * * *` 与 `*/N * * * *`），文件锁防重叠

### 安全

- 默认 dry-run，写操作需 `--apply`
- 非 root、只读根文件系统、`cap_drop: ALL`、`no-new-privileges`
- 媒体库只读挂载
- 日志凭据脱敏
- 115 巡检默认关闭

### 已知限制

- 不自动补建 strm（涉及跨容器调用，留待后续版本）
- 不自动重试失败记录，只做分类与预算统计
- Emby 匹配依赖 Path 前缀，两边挂载路径需一致
- MoviePilot 接口结构可能随版本变化，API 失败时降级只读 sqlite