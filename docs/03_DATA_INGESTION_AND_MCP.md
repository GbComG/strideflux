# 03 · DATA_INGESTION_AND_MCP — 数据源与同步系统技术规范

**定位**：本项目重点文档。定义适配器、MCP 接入、统一数据同步服务、同步可靠性机制与凭证安全。
**一句话约束**：**所有同步触发方式（手动 / Agent / 定时）最终调用同一个后端统一同步服务，禁止三套逻辑。**

---

## 1. 数据源类型与总体结构

初期支持三种接入方式，**互相独立**：

| 类型 | 标识 | 依赖外部平台 | 说明 |
|---|---|---|---|
| 手动导入 | `manual` | 否 | CSV/JSON 文件导入，系统必须单独可用 |
| COROS（高驰）MCP | `coros_mcp` | 是 | 独立适配器；官方是否开放本项目可用 MCP、协议与权限均待验证 |
| Garmin MCP | `garmin_mcp` | 是 | 独立适配器；用户已有 Taxuspt/garmin_mcp 本地环境基础，需只读核验后复用 |

```
DataSource(配置) → Adapter(取数) → 原始记录 → NormalizationService → 去重/关联 → Activity
```

**硬性要求**：

- 数据源接入是**可选功能**，MCP 连接不得成为系统运行的前置条件。
- **Garmin 已有环境事实**：用户此前提供过 `Taxuspt/garmin_mcp` 第三方实现、本地 HTTP MCP 地址 `http://127.0.0.1:8765/mcp`、约 157 个工具及 DSH 可调用的背景。上述是既有环境信息，不等于当前开发机已验证可达；Phase 1 只读检查，Phase 3 在目标运行环境重新验证健康状态、协议、工具清单和实际数据字段。不得复制、输出或改写 Token。
- **COROS 状态**：现有项目资料不足以证明用户已有可用 COROS MCP 服务。必须先核实官方开放文档、账号权限和真实可调用能力；未核实前不得写成已接入或可用。
- 真实连接是目标；模拟适配器用于离线开发、自动化测试和异常注入，不得作为真实接入验收证据。
- 用户可只用手动导入；可只连一个平台；可同时连两个平台。
- 停用/断开数据源**不删除**历史训练数据。
- 删除数据源连接配置与删除训练记录是**两个独立操作**，UI 与 API 都不得合并。

---

## 2. 适配器接口（统一契约）

所有适配器实现同一契约，差异封装在内部：

```python
class SourceAdapter(Protocol):
    source_type: str                      # manual | coros_mcp | garmin_mcp | mock

    def test_connection(self, cfg: SourceConfig) -> ConnectionResult:
        """检查网络/进程可达性、认证有效性；不取业务数据。"""

    def list_capabilities(self, cfg: SourceConfig) -> CapabilitySet:
        """返回：可用工具清单、是否支持增量、是否支持分页、单页上限、支持的运动类型。"""

    def fetch_page(self, cfg: SourceConfig, cursor: PageCursor | None,
                   since: datetime | None, until: datetime | None) -> PageResult:
        """按游标取一页原始记录；返回 records、next_cursor、has_more、server_meta。"""

    def normalize(self, raw: dict) -> NormalizedRecord:
        """委托 NormalizationService 完成映射；适配器只负责字段搬运与平台差异说明。"""
```

`CapabilitySet` 至少包含：

| 字段 | 用途 |
|---|---|
| `tools: list[ToolInfo]` | 展示"可用工具能力"，也决定同步策略（哪些工具能取训练列表/详情/曲线） |
| `supports_incremental` | 是否支持按时间水位增量 |
| `supports_pagination` | 是否支持分页；不支持时必须设计替代策略 |
| `page_size_max` | 单页上限，决定批次大小 |
| `supported_sport_types` | 支持的运动类型，用于校验与提示 |

**禁止**：在适配器之外（路由、服务、Agent、前端）出现任何平台专有字段名或认证流程。

---

## 3. 手动导入适配器（`manual`）

- 输入：用户上传的 CSV/JSON（流程、映射、校验见 `02` §2）。
- 能力：`supports_incremental = true`（按内容指纹去重，等价增量效果）；`supports_pagination = true`（按文件分批读取，默认 500 行/批）。
- 无网络依赖、无认证、无外部故障面，**必须能在离线环境完整跑通**。
- 文件上传、预览和字段映射由 `ImportService` 负责；执行导入时创建 `trigger_type = manual_import` 的 `SyncJob`，并复用统一执行管线中的标准化、校验、去重、入库、计数与日志能力。手动导入不调用外部 MCP，也不要求网络连接。
- 导入同样生成 `SyncJob`（`trigger_type = manual_import`），以获得统一的统计与日志〔D-13〕。

### 3.1 导入预览的实现约定（P2-T1，已实现）

**端点**：`POST /api/v1/data/import/preview`（`multipart/form-data`：`file` 必填，`format`、`mapping` 可选）。**只读**：只查 `user_profiles.timezone`，不建 `SyncJob`、不写任何业务表；执行与入库见 P2-T3。

**`mapping` 字段结构**（请求内 JSON，不新增顶层参数，零契约变更）：

```json
{
  "fields": { "started_at": "日期", "distance_m": "距离", "duration_s": "时长" },
  "units": { "distance": "km" },
  "tz_offset_min": 480
}
```

- `fields`：canonical → 来源列名；支持 `started_at`、`activity_type`、`duration_s`、`distance_m`、`avg_hr`、`max_hr`、`avg_pace_s_per_km`、`title`、`note`。**空字符串表示取消该字段的映射**；未知 canonical / 未知列名 → `IMPORT_MAPPING_INVALID`。
- `units.distance`：`m` / `km` / `mi`（接受"米/公里/英里"）。**未确认且单元格也没有单位后缀时，不换算、不显示数值**，在 `issues` 里给 `row=0, level=error, field=distance_m`。
- `tz_offset_min`：整数分钟（东为正）。缺省时依次取 `user_profiles.timezone` → 默认 `+08:00`（回落默认会以 `info` 明示）。

**问题（`issues`）语义**：`row=0` 为文件级，`row≥1` 为数据行序号（不含表头）；`level` 严格三级（`error` 不可入库 / `warning` 入库但标记 / `info` 换算说明），字段来自 canonical 或 `file`。响应最多返回 200 条，超出时末条为截断说明。

**已知限制**（不是缺陷，是取舍）：预览只校验前 2000 行（以 `info` 明示）；预览不查数据库重复（执行时才计算新建/合并/跳过）；映射模板保存在本机浏览器（无模板表与端点，Q-06 待定）；CSV 某行列数多于表头时整体拒绝并给出行号（避免静默错位）。

---

## 4. COROS（高驰）MCP 适配器（`coros_mcp`）

### 4.1 已核实事实（2026-11-16，见审计 §6）与仍待核实项

**已核实（官方文档 + 端点实测，可直接作为设计依据）**

| 项 | 已核实内容 |
|---|---|
| 服务地址 | 入口 `https://mcp.coros.com/mcp`；CN 区 `https://mcpcn.coros.com`（resource `https://mcpcn.coros.com/mcp`）；US 区 `https://mcpus.coros.com` |
| 授权协议 | OAuth 2.0 Authorization Code + **PKCE（S256）**；AS 元数据 `https://mcp.coros.com/.well-known/oauth-authorization-server`，issuer `https://mcpus.coros.com` |
| 端点 | `authorization_endpoint=/oauth2/authorize`、`token_endpoint=/oauth2/token`、`revocation_endpoint=/oauth2/revoke`、`device_authorization_endpoint=/oauth2/device_authorization`、`registration_endpoint=/connect/register` |
| 授权类型 | `authorization_code`、`refresh_token`、`device_code`、`token-exchange` |
| scopes | `openid`、`mcp.tools`、`offline_access` |
| 申请门槛 | 官方明确 "No application or approval required"（无需申请/审批） |
| 使用限制 | 单用户授权（single-user）、**无 webhook**、**不提供 GPX**、无双向同步、**FIT 下载 50 次/自然日** |
| 未授权调用 | `POST initialize` → **401** + `WWW-Authenticate: Bearer resource_metadata=".../.well-known/oauth-protected-resource/mcp"`（响应头 `mr=mcp_cn_prod`） |

**仍待核实（必须以真实调用为准，不得推断）**

| 项 | 内容 |
|---|---|
| 工具列表 | 精确工具名、入参、返回字段、分页方式 —— 只能由 `tools/list` 实测确定 |
| 数据范围 | 可读取的训练类型、历史深度、是否含分段与采样流 |
| 频率限制 | 除 FIT 50/日外的 API 配额、并发上限 |
| 本地回调 | Windows 回环回调 + 动态客户端注册的实际可行性 |

> **结论**：服务存在且协议明确，但"能连上"≠"能同步"。工具名与字段一律以 `tools/list` 为准；未拿到即标注 ⚠待验证，不得凭印象编写。

### 4.2 必须实现或预留的能力

- COROS 独立配置页面（与 Garmin 页面不共用表单逻辑，只共用组件）
- 启用 / 停用
- MCP 服务连接配置（地址、协议、必要参数）
- 必要的认证配置（Token / 授权流程），凭证加密存储
- 连接状态检测（独立于同步）
- 可用工具能力检查（展示工具名与描述，来源为真实 `list_capabilities`）
- 用户主动触发同步
- 同步进度与结果展示
- 最近同步时间
- 同步失败原因（可读文案，非原始堆栈）
- 后续重新连接能力（重授权、替换凭证）

### 4.3 环境受限时的降级方案

真实接入是**默认交付标准**：Phase 3 必须完成真实连接、工具发现与至少一次真实同步。仅当账号/网络条件确实不具备时，才以模拟适配器补齐流程，并在 `内部项目记录` 与界面明确标注"当前环境未完成真实接入"，不得把模拟结果当真实结果〔D-22〕。

---

## 5. Garmin MCP 适配器（`garmin_mcp`）

### 5.1 设计要求

- Garmin 独立配置页面、启用/停用、连接信息配置、认证配置、状态检测、查看可用工具、训练数据同步、结果展示、失败提示。
- 支持**后续替换其他 Garmin MCP 实现**：适配器工厂按 `implementation` 字段选择具体客户端，业务层无感。
- **禁止**把某个第三方 Garmin MCP 的内部代码与核心业务逻辑耦合（不得直接 import 其模块到服务层）。

### 5.2 复用优先原则

用户已有 `Taxuspt/garmin_mcp` 本地环境基础。**先只读检查并复用可验证接口**，不要重新实现 Garmin 抓取逻辑。既有服务、配置、进程与凭证不得被覆盖、删除或迁移；不得把 Token 内容写入项目文档、日志或版本库。当前地址与工具数量属于此前提供的环境线索，实施时必须重新验证，不能硬编码为所有环境的固定值。

### 5.3 常见形态与待验证点

| 项 | 说明 |
|---|---|
| 运行方式 | 用户现有环境此前报告为本地 HTTP MCP：`http://127.0.0.1:8765/mcp`；实际协议、进程与启动方式在 Phase 1/3 只读核验，必要时仍须支持其他实现 |
| 会话保持 | 此前环境信息显示使用 Token 文件并具备自动刷新机制；具体路径、有效期与刷新行为只在本机核验，不复制 Token |
| 工具清单 | 训练列表、单次详情、采样流、分段等工具名与分页能力⚠待验证 |
| 数据粒度 | 是否提供逐秒流、是否提供 GPS 轨迹⚠待验证 |

---

## 6. MCP 通信与认证（通用规范）

| 项 | 规范 |
|---|---|
| 客户端 | 每个数据源实例独立客户端；生命周期与数据源配置绑定，随用随建 |
| 连接 | 建立 → 初始化（版本协商）→ 工具发现 → 调用 → 关闭；每次同步复用连接直至结束 |
| 超时 | 连接 10s、单次调用 30s（可配置）；超时计入失败并可重试 |
| 认证 | 凭证只从加密存储读取，运行期在内存中使用，**不落日志、不回传前端** |
| 令牌刷新 | 支持刷新时自动刷新；刷新失败 → 数据源状态置"需要重新授权"，不进入无限重试 |
| 协议差异 | COROS 与 Garmin 的连接方式不同，`mcp/client_base.py` 提供抽象，各自实现⚠待验证 |
| 工具调用白名单 | 只允许调用本适配器声明的工具集合；未知工具直接拒绝并记日志 |
| 响应校验 | 校验结构、字段类型、分页游标；异常响应进入"数据异常"分类而非静默丢弃 |

**外部 MCP 能力未验证时**：文档列出"待验证能力清单"，代码使用集中常量 + 明确 TODO 标记，禁止散落猜测值。

---

## 7. 统一数据同步服务（`SyncService`）

### 7.1 唯一入口

```python
def run_sync(
    user_id: int,
    data_source_id: int,
    trigger_type: Literal["manual", "agent", "scheduled", "manual_import"],
    options: SyncOptions,          # 时间范围、全量/增量、是否重试、批次大小
    requested_by: RequestContext,  # 用户请求上下文，用于权限与审计
) -> SyncJobResult
```

- **所有触发方式只调这一个函数**；前端按钮、Agent 工具、定时任务均不得自行拼装取数—入库流程。
- 函数内部统一完成：权限校验 → 数据源状态校验 → 水位计算 → 分页拉取 → 标准化 → 去重/关联 → 落库 → 统计 → 日志。
- 并发保护、重试、断点、日志全部在服务内部实现，调用方无感。

### 7.2 三种触发方式

| 触发 | 入口 | 要求 |
|---|---|---|
| **手动同步** | `POST /sources/{id}/sync`（数据源管理页） | 用户点击即授权；返回 `job_id`，前端轮询/订阅进度；并发冲突时返回"已有任务执行中" |
| **Agent 触发同步** | Agent 工具 `trigger_data_sync`（见 `04` §6） | 仅当用户在同一轮明确要求同步，或授权策略允许；执行前向用户展示"将同步哪个数据源、时间范围"并获确认〔补〕；结果以结构化摘要返回对话 |
| **定时同步** | **APScheduler**（进程内调度）〔D-06〕 | 按数据源配置的周期触发，**默认全局关闭**，需在数据源上显式开启；同一数据源同一时刻只允许一个任务；失败按退避策略重试并在数据源页显示 |

> Agent 触发同步与定时同步属重构任务书新增要求〔补〕；原始任务书仅要求"用户主动触发同步"。二者均复用同一服务，权限更严格（见 `04` §9）。

### 7.3 增量同步

- **水位（watermark）**：每个数据源保存 `last_record_started_at` 与 `last_success_at`（按记录时间而非同步时间，避免时区/补录问题）。
- 拉取窗口 = `[watermark - overlap, now]`，`overlap` 默认 7 天（可配置），用于捕获补录、时区修正与延迟上报。
- 不支持增量能力的来源：退化为"按时间分片全量"策略（如按月分片，逐片拉取），并在能力检查中明确标注。
- 首次同步：按配置的历史深度（默认 12 个月）分片拉取，避免一次性全量超时。

### 7.4 幂等与去重

| 层 | 机制 |
|---|---|
| 记录级 | 唯一键 `(user_id, source_type, source_record_id)` + upsert；重复拉取不新增、不重复计数 |
| 批次级 | 批次幂等键（`job_id + page_cursor`），任务重跑时已完成批次默认跳过（可配置强制重跑） |
| 内容级 | `record_hash` 兜底，防止来源 ID 变更导致重复 |
| 跨来源 | 按 `02` §6.2 匹配规则合并，不重复创建 `Activity` |

验证口径：**同一时间范围连续同步两次，第二次"新增"必须为 0**（`03` §11 有对应测试）。

### 7.5 分页与批次

- 页大小取自 `page_size_max`（未知时默认 50）；批次入库大小默认 200 条/事务。
- 每批次成功后立即提交并更新 checkpoint（`cursor` + `last_record_started_at`），保证失败可续。
- 页数上限保护（默认 200 页/任务），触顶则任务标记 `partial` 并提示"存在更多数据，请扩大范围或分批同步"。
- 排序要求：按记录时间升序（若来源不支持排序，按来源默认顺序并记录说明）。

### 7.6 并发控制

| 维度 | 策略 |
|---|---|
| 同一数据源 | 互斥锁（**数据库行锁 `SELECT ... FOR UPDATE`**，单实例部署前提）〔D-02〕；并发请求返回 `409 sync_in_progress`，不排队堆积 |
| 同一用户 | 最多同时 2 个同步任务（可配置），避免打满外部配额与数据库 |
| 全局 | 信号量限制并发适配器调用总数 |
| 超时释放 | 任务心跳超时（默认 5 分钟无进度）判定为中断，释放锁并置 `failed(interrupted)` |

### 7.7 失败重试

| 错误类 | 行为 |
|---|---|
| 网络/超时/5xx/429 | 指数退避重试，默认 3 次（1s/3s/9s，带抖动） |
| 认证失效 (401/403) | **不重试**，立即置数据源"需要重新授权"，提示用户重连 |
| 数据格式异常 | 重试 1 次后跳过该记录，累计到 `skipped` 并记日志 |
| 配额耗尽 | 停止本任务，置 `partial`，提示稍后重试 |

### 7.8 异常恢复

- 任务级 checkpoint 持久化（游标 + 水位 + 已处理计数）；进程重启后可从最后成功批次续跑。
- 启动时扫描超时未结束的任务，置为 `failed(interrupted)` 并记录原因，避免"僵尸 running"。
- 恢复后再次拉取的窗口包含 overlap，确保边界记录不漏。
- 任何恢复动作都写入 `sync_events`（`event_type = resumed`）。

---

## 8. 同步任务状态与日志

### 8.1 任务状态机

```
pending → running → succeeded
                  ├→ partial      （部分成功：有跳过/触顶/配额中断）
                  ├→ failed       （可含 retrying 子状态）
                  └→ cancelled    （用户主动取消）
pending/running → failed(interrupted)  （超时/进程重启）
```

| 状态 | 含义 | UI |
|---|---|---|
| `pending` | 已创建未执行 | 排队中 |
| `running` | 执行中（含重试） | 进度条 + 当前批次 |
| `succeeded` | 全部成功 | 绿色 |
| `partial` | 部分成功 | 黄色 + 原因 |
| `failed` | 失败 | 红色 + 可读原因 |
| `cancelled` | 用户取消 | 灰色 |

### 8.2 统计字段

`fetched` / `created` / `updated` / `merged` / `skipped_duplicate` / `skipped_invalid` / `failed_records` / `pages` / `duration_ms` / `records_since` / `records_until`。

### 8.3 日志（`sync_events`）

| 字段 | 说明 |
|---|---|
| `sync_job_id` | 关联任务 |
| `level` | info / warning / error |
| `event_type` | connect / discover_tools / page_fetch / normalize / dedup / insert / retry / resumed / error |
| `code` | 稳定错误码（如 `MCP_AUTH_EXPIRED`、`PAGE_TIMEOUT`） |
| `message` | 面向用户的可读描述 + 内部细节分离 |
| `record_ref` | 可选，关联来源记录 ID |
| `payload` | 结构化附加信息（**脱敏后**） |

日志要求：结构可查询、可按任务与数据源筛选、默认保留 30 天、**禁止打印完整 Token / 密钥 / 凭证 URL 参数**。

---

## 9. 数据源管理页面的业务要求

### 9.1 每个数据源展示

名称、平台标识、接入类型、当前状态、是否启用、最近连接时间、最近同步时间、最近同步结果、可执行操作。

### 9.2 状态（八态）

| 状态 | 触发 |
|---|---|
| 未配置 | 无连接信息 |
| 已配置 | 信息完整但未测试/未连接 |
| 连接中 | 正在测试连接或建立会话 |
| 已连接 | 连接与认证有效（**不代表数据已同步**） |
| 需要重新授权 | Token/授权失效，必须由用户重新授权；不进入无限重试 |
| 同步中 | 存在 `running` 任务 |
| 同步失败 | 最近一次任务 `failed` / `partial` |
| 已停用 | 用户关闭启用开关 |

### 9.3 连接与同步分离（必须体现）

- "连接成功 ≠ 数据已同步"：连接只验证可达与认证；同步是独立动作。
- 提供：测试连接、查看工具能力、手动同步、查看同步记录、查看失败信息、必要时重新同步、取消进行中的同步。
- 停用数据源：仅停止后续同步与定时任务，历史训练保留。
- 删除连接配置：清除凭证与配置，历史训练保留；UI 必须明确二次确认文案（"仅删除连接配置，不会删除训练记录"）。

### 9.4 同步机制要求

需考虑分页、时间范围、重复数据、增量同步；外部 MCP 不支持增量/分页时，按实际能力设计替代策略，并在页面标注能力差异。**不得假设所有 MCP 同步方式相同。**

---

## 10. 安全要求（凭证与数据隔离）

| 要求 | 落地方式 |
|---|---|
| 不将 Token/密码写死在源码 | 全部存数据库加密列 + 环境变量根密钥 |
| 敏感配置不暴露前端 | 接口只返回掩码（`****abcd`）；前端无任何明文凭证 |
| 凭证安全保存 | **AES-GCM**（Fernet 作为兼容备选）〔D-04〕；密钥来自 `APP_ENCRYPTION_KEY` 环境变量 |
| 日志不打印完整密钥 | 统一脱敏过滤器，命中 `token/secret/password/authorization/cookie` 键名即掩码 |
| 数据源配置按用户隔离 | 所有读写强制 `user_id` 作用域；跨用户访问返回 403 |
| 停用不删数据 | 停用只改状态位 |
| 删除配置 ≠ 删除记录 | 两个独立接口、两个独立确认 |
| 同步须有授权与反馈 | 每次触发记录 `trigger_type` + 操作人 + 时间；结果可见 |
| 最小权限 | 数据源只授予所需工具范围；未来 Agent 调用 MCP 工具必须限定范围 |

---

## 11. 同步可靠性验收要点

1. 同一范围连续同步两次，第二次新增 = 0（幂等）。
2. 分页中断后重启，任务从 checkpoint 续跑，不重复入库。
3. 同一数据源并发触发两次，第二次返回 409，且只有一个任务在跑。
4. 模拟 401 后任务不重试，数据源进入"需要重新授权"。
5. 模拟 429 后按退避重试并最终成功或 `partial`。
6. 进程被杀后重启，僵尸任务置 `failed(interrupted)`。
7. 同一次训练从两个来源进入，`Activity` 只有 1 条，`activity_sources` 有 2 条。
8. 停用数据源后历史训练仍可查询；删除配置后训练仍在。
9. 日志与前端响应中检索不到完整凭证。

> 测试用例与断言细节见 `06_TESTING_AND_DEPLOYMENT.md` §4。
