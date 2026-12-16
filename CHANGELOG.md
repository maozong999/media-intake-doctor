# 更新日志

## 0.3.1

修 0.3.0 里几处会「看起来正常、实际漏检」的问题，并把网页配置页补齐。测试从 46 项扩到 58 项。

### 修复：会漏检的逻辑

- 多根目录：`cms` 检查的孤儿判定仍按单根目录过滤，第二个库的孤儿记录被静默丢弃；现统一按全部根目录判断
- 分集下钻：剧级元数据正常才下钻分集，导致「剧级正常、分集全是占位」的剧完全漏检；现改为剧级与分集独立判定
- 分集占位：nfo 里写着「第 N 集」被当成有效内容，误判为可刷新；现识别占位标题，正确归入源数据缺失
- 旧版本残留：同一集多次整理时，条目展示的文件仍停留在旧版本；现随最新记录同步更新，旧版本路径记入 `stale_versions`
- 并发写：Emby 分集并发拉取时 `errors`/`episodes` 无锁写入，可能丢条目；现加锁保护
- 通知失败：推送异常会被计入本轮错误，把体检结论拖成失败；现只记录 `notify.message`，不影响 `ok`
- Emby 扫描中：只做跳过，扫描结束后不重查；现最多等待 120 秒、每 15 秒重查一次，仍忙才标 `emby_skipped`
- 路径映射：全部记录都落在根目录外时只显示 0 条，看不出配置错；现追加「路径映射可能配置错误」提示

### 新增

- 持续异常轮次：`streak` 累计同一异常连续出现轮数，报告单列「长期未解决」
- 网页操作审计：任务触发、任务开关写入 `state/audit.log`（JSON 行、600 权限、不记录口令与令牌）
- 配置校验：整数项严格解析并带字段名；`refresh_per_day`、`http_timeout_seconds`、`window_days`、`report_keep_days` 等 11 项加范围校验
- 网页配置页补齐：分集下钻开关、单条每日刷新上限、信任反代头、Cookie 仅 HTTPS
- 报告新增章节：长期未解决、旧版本残留、分集下钻统计
- 示例地址改为中性写法（`http://moviepilot:3000`、`http://emby:8096`），不再出现内网 IP


## 0.3.0

把「只能 docker exec 看报告」变成「打开网页就能用」，同时把宿主机上散落的巡检脚本收进镜像。测试从 31 项扩到 46 项。

### 新增：网页控制台（默认关闭）

- 登录页 + 会话鉴权：PBKDF2-SHA256 口令哈希、HMAC 签名 Cookie、CSRF 校验、同 IP 失败锁定
- 概览页：最近体检、异常条目、本地/Emby 缺集、新增与恢复、strm 缺口、重复季目录、任务节奏
- 报告页：按任务分类列出历史报告，在线渲染 Markdown，读取限定在报告目录内
- 任务页：查看节奏/下次/上次结果，可立即运行、停用启用
- 配置页：媒体库、MoviePilot、Emby、CMS、通知、任务、忽略规则、改口令；保存前完整校验，失败不留半截配置
- 安全响应头：CSP、`X-Frame-Options: DENY`、`nosniff`、`no-referrer`、`no-store`
- 零 JavaScript、零第三方依赖，镜像体积不变
- `--set-password` 生成口令哈希；`INTAKE_WEB_PASSWORD` 支持启动时即时哈希、不落盘
- 网页触发任务默认只读，需 `web.allow_apply=true` 且 `dry_run=false`

### 新增：多任务调度

- `[[jobs]]` 配置多个任务，各自独立 cron，单工作线程串行执行，避免同时打爆 Emby
- 内置任务：`intake`（入库体检）、`metadata`（元数据新鲜度）、`cms`（CMS 只读核对）、`strm_gap`（strm 缺口）、`season_dup`（重复季目录）
- 任务状态落盘 `state/jobs.json`，重启后保留上次结果
- 不写 `[[jobs]]` 时，顶层 `schedule` 自动作为单个 `intake` 任务，0.2.x 配置可直接升级
- 非体检任务写独立报告 `latest-<kind>.md/json`，不覆盖 `latest.md`

### 新增：巡检任务（全部只读）

- `strm_gap`：按 MoviePilot 整理记录核对本地 strm/媒体文件，输出 `missing_strm`、`missing_file`、`dir_missing`、`local_unreadable`；不访问 115
- `season_dup`：识别 `Season 1` / `Season 01` / `S01` / `第1季` 等重复季目录；只报告，不删除、不移动

### 变更

- `--daemon` 改为统一调度器，支持多任务；`--web` 单独启动网页控制台
- `--health` 在只开巡检任务时，改看调度器里最近一次任务结果
- Dockerfile 暴露 8080；compose 增加 `127.0.0.1:8080` 映射与网页环境变量
- `config.example.toml` 增加 `[[jobs]]` 与 `[web]` 示例

### 刻意不做

- 不内置 115 目录巡检（风控风险）
- 不内置重复目录自动删除（不可逆）
- 不内置 strm 自动补建（需跨容器调用）

## 0.2.0

以「把 0.1.x 里说得到但做不到的地方补齐」为目标的重构版本。核心逻辑重写，测试从 11 项扩到 28 项。

### 修复（0.1.x 的实际缺陷）

- **电影被当剧集处理**：电影条目不再套季集逻辑，改走 Movie 分支，消除「电影缺集」误报
- **路径前缀裸比较**：`/media2` 不再被误判为 `/media` 下，改用 `os.sep` 边界判断
- **本地扫描不递归**：剧集目录下的 `Season 1/` 子目录现在会被扫到
- **时间口径不一致**：全部统一走 `clock`，不再混用 `datetime.now(timezone.utc)` 与 UTC+8
- **Emby 查询失败仍出绿报告**：查询失败或整轮超时的条目显式标 `emby_skipped`，不再把「没查」显示成「正常」
- **Emby 全库拉取**：`/Items` 改为分页（2000/页），只对匹配到的剧拉分集，大库不再超时
- **刷新预算只判不扣**：`allowed()` 与 `consume()` 分离，dry-run 不再写状态文件
- **`total_timeout_minutes` 未生效**：新增 `Deadline`，到点后不再发起新请求
- **`skip` 类失败混入待处理**：`summarize()` 单独统计 skip，新增 `actionable` 计数
- **通知重复打扰**：新增上轮快照对比，默认只推新增异常与恢复项
- **Server酱 key 可能进日志**：通知统一走 `http.request()`，key 只出现在请求 URL，不进日志与正文
- **`--daemon` 不跑首轮**：启动先跑一轮再进入调度
- **健康检查只看 import**：`--health` 改为判断最近一次运行是否成功且未超过 2 个调度周期
- **cron 语义含糊**：只接受 `M H * * *`、`*/N * * * *`、`M */H * * *`，其他写法启动即报错

### 新增

- `--demo`：离线演示，用内置假数据跑完整链路并打印报告，不连任何服务、不发通知
- `--health`：业务级健康检查，供 Docker HEALTHCHECK 使用
- 多媒体库根目录：`library_roots` / `INTAKE_LIBRARY_ROOTS`
- 时区可配：`INTAKE_TZ_OFFSET`，默认 UTC+8，支持半小时时区
- 越界记录统计：不在任何媒体库根下的记录计入 `out_of_scope`，无 dest 计入 `no_dest`
- 上轮对比：报告新增「新增 / 恢复 / 持续 / 消失」章节
- 人工待办清单：`todo-<时间戳>.md`，把整理失败、入库异常、可刷新元数据、CMS 孤儿收敛成清单
- CMS 只读核对：动态探测表名与列名，只读 sqlite，`cms.strict` 可把孤儿记录计入异常
- 异常静音：`ignore.paths` / `ignore.titles`
- 配置校验：cron、数值范围、目录存在性、通知类型、`p115.enabled=true` 直接报错
- 环境变量覆盖 `limits` 子段
- Emby 分集并发拉取：`limits.emby_workers`（默认 4，1~16）
- MoviePilot 翻页提前收敛：翻到早于窗口的页即停
- `--check` 增加媒体库可读性检查（容器内 uid 是否有 r-x）

### 变更

- 报告文件名统一为 `report-<时间戳>.json/.md`，`latest.*` 原子写
- 报告新增版本号、模式、本轮错误、配置摘要
- compose 增加 `init: true`、`stop_grace_period`、日志轮转（10m × 3）
- Dockerfile 增加 `STOPSIGNAL SIGTERM`，HEALTHCHECK 改为 `--health`
- 移除未实现的 `p115` 配置段与 `list_dirs_per_run`，不再承诺做不到的事
- README 重写，补齐 `--demo`、多根目录、时区、健康检查、已知限制

### 安全

- 默认 dry-run、媒体库只读挂载、非 root、只读根文件系统、`cap_drop: ALL`、`no-new-privileges` 全部保留
- 明确不实现 115 目录巡检，配置开启即启动失败
- 日志脱敏扩展到 URL path 中的长密钥片段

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