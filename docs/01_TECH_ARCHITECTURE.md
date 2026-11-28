# 01 · TECH_ARCHITECTURE — 整体技术架构

**定位**：说明系统如何协作：分层、目录、接口、数据流、运行方式。
**上游**：`00_PROJECT_MASTER.md`（全局原则）；**下游**：各模块文档与阶段任务。

---

## 1. 分层总览

系统采用四层结构，边界固定：

| 层 | 组成 | 职责 | 禁止做的事 |
|---|---|---|---|
| 前端层 | React + TS + Vite + Tailwind + ECharts | 页面、交互、可视化、配置、对话体验 | 不做统计计算；不接触凭证；不直连数据库 |
| 应用层 | FastAPI 路由 + 依赖注入 + 鉴权 | 请求校验、用户上下文、权限判定、编排服务 | 不写平台专有取数逻辑 |
| 服务层 | 训练记录服务、分析服务、导入服务、导出服务、`SyncService`、`NormalizationService`、`ToolRegistry` | 业务规则、计算口径、事务边界 | 不直接操作模型上下文 |
| 基础层 | SQLAlchemy 模型 + MySQL + Alembic + 适配器 + LLM/MCP 客户端 | 持久化、迁移、外部通信 | 不含业务判断 |

**依赖方向单向向下**：前端 → 应用层 → 服务层 → 基础层。禁止反向依赖，禁止跨层调用基础层细节（如路由中直接写 SQL）。

---

## 2. 前端架构

```
frontend/
├── src/
│   ├── pages/            # 7 个模块页面 + 训练详情页
│   ├── features/         # 按业务域聚合（activities / analysis / data / sources / agent / settings）
│   ├── components/       # 通用组件（Card, StatCard, DataTable, ChartCard, StatusBadge, EmptyState, Toast, Skeleton）
│   ├── charts/           # ECharts 封装：统一主题、单位、空数据、加载态
│   ├── api/              # 请求封装、类型定义、错误归一化
│   ├── hooks/            # 数据获取、筛选状态、分页
│   ├── styles/           # Tailwind 配置与设计令牌（见 05）
│   └── router.tsx
└── vite.config.ts
```

- 技术栈：React + TypeScript + Vite + Tailwind CSS + ECharts；轨迹地图采用 **Leaflet**（备选 MapLibre）〔D-01〕；底图服务需满足国内可用性与合规⚠待验证。
- 状态管理：以页面/业务域为界，服务端数据通过请求层缓存，避免全局大 store。
- 图表统一走 `charts/` 封装：入参为后端返回的结构化序列，前端不自行计算数值，只做比例映射与格式化。
- 类型定义与后端 Schema 保持一致（字段名、单位、可空性）。

---

## 3. 后端架构

```
backend/
├── app/
│   ├── main.py                 # 应用装配、中间件、异常处理
│   ├── api/v1/                 # 路由：activities / analysis / data / sources / agent / settings / system
│   ├── core/                   # 配置、鉴权、加密、日志、错误码
│   ├── models/                 # SQLAlchemy 模型
│   ├── schemas/                # Pydantic 请求/响应模型
│   ├── services/               # activity / analysis / import / export / sync / normalization / report
│   ├── adapters/               # base.py / manual.py / coros.py / garmin.py / mock.py
│   ├── mcp/                    # MCP 客户端封装（连接、认证、工具调用）⚠待验证
│   ├── agent/                  # 编排器、提示词、上下文管理
│   ├── tools/                  # 工具实现与注册表
│   └── jobs/                   # 定时调度入口
├── alembic/                    # 迁移脚本
└── tests/
```

- FastAPI 提供 REST API 与（Agent 场景）流式输出通道；同步请求采用同步 SQLAlchemy 会话以保证事务语义清晰。
- 统一错误结构：`{code, message, detail, request_id}`；HTTP 状态与业务错误码分离。
- 全局中间件：请求 ID、结构化日志（敏感字段脱敏）、异常兜底。
- 所有查询必须带 `user_id` 作用域，由鉴权依赖注入强制注入，禁止从请求体读取 user_id。
- **仓储层强制签名约束**：所有 repository 方法的第一个参数必须是 `user_id`（`def list_activities(user_id: int, ...)`），由类型检查与 CI 静态扫描保证；禁止出现不带 user_id 的查询函数〔D-21〕。

---

## 4. 数据库架构

- MySQL 单库；SQLAlchemy 声明式模型；Alembic 管理迁移（每次模型变更必须产生迁移脚本）。
- **表结构的唯一事实源是 `docs/contracts/schema.sql`**：改字段先改契约，再写迁移，CI 校验二者结构一致〔D-20〕。
- 三类数据分区存放（详见 `02` §3）：
  - **原始层**：来源原始记录与原始文件（可追溯、不可变）；
  - **标准层**：统一 `Activity` 及其子表；
  - **计算层**：派生指标（默认实时计算，必要时落快照）。
- 索引原则：`(user_id, started_at)`、`(user_id, activity_type, started_at)`、`(data_source_id, source_record_id)` 唯一约束、`(activity_id, stream_type, sample_index)`。
- 删除策略：软删除用于用户可见记录（保留追溯），物理删除仅用于合规清理；数据源断开不得删除历史训练（见 `03` §9）。

---

## 5. API 通信

- 统一前缀 `/api/v1`，资源化命名；分页统一 `page` / `page_size`（默认 20，上限 200）+ `total`。
- **接口契约以 `docs/contracts/openapi.yaml` 为准**：路径、参数、字段、错误码、枚举均以该文件为事实源；CI 比对实际路由与契约，缺漏即失败〔D-20〕。
- 时间一律 ISO 8601 带时区（存储 UTC，展示按用户时区）。
- 主要端点族：

| 族 | 端点示例 | 说明 |
|---|---|---|
| 系统 | `GET /system/health`、`GET /system/version` | 健康检查、版本 |
| 训练记录 | `GET/POST /activities`、`GET/PATCH/DELETE /activities/{id}`、`GET /activities/{id}/laps`、`GET /activities/{id}/streams` | CRUD、详情、分段、曲线 |
| 分析 | `GET /analysis/summary`、`/analysis/volume`、`/analysis/pace`、`/analysis/hr`、`/analysis/structure`、`/analysis/trend` | 入参为时间范围/筛选条件，出参为结构化序列 |
| 数据 | `POST /data/import/preview`、`POST /data/import`、`GET /data/import/{task}`、`GET /data/export`、`GET /data/quality` | 导入预览、执行、导出、质量报告 |
| 数据源 | `GET/POST /sources`、`PATCH/DELETE /sources/{id}`、`POST /sources/{id}/test`、`GET /sources/{id}/capabilities`、`POST /sources/{id}/sync`、`GET /sources/{id}/sync-jobs`、`GET /sources/{id}/logs` | 配置、测试连接、能力检查、触发同步、任务与日志 |
| Agent | `POST /agent/conversations`、`GET /agent/conversations`、`POST /agent/conversations/{id}/messages`（或流式 `.../stream`）、`GET /agent/messages/{id}/tool-calls` | 会话、消息、工具调用记录 |
| 设置 | `GET/PUT /settings`、`PUT /settings/llm` | 用户偏好与大模型配置（密钥加密保存且不回显） |
| `GET/PUT /profile/me` | 身体指标档案与心率区间设置，集中在系统设置中维护 |

- 端点路径为实现约定〔D-07〕，可调整命名，但**资源语义与权限边界不得改变**。
- 流式通道用于 Agent 逐字输出与工具状态推送；采用 **SSE** 实现（不可用时退化为轮询）〔D-08〕。

---

## 6. 模块划分与依赖关系

| 模块 | 依赖 | 被依赖 |
|---|---|---|
| 训练记录服务 | 模型、标准化服务产物 | 分析、Agent 工具、导出 |
| 分析服务 | 训练记录服务、指标口径（`02` §9） | Dashboard、分析页、图表工具、报告工具 |
| 导入服务 | 适配器（Manual）、标准化服务、去重服务 | 数据管理页、同步服务 |
| `SyncService` | 适配器、标准化服务、任务与日志模型 | 数据源页、Agent 同步工具、定时任务 |
| `ToolRegistry` | 各业务服务 | Agent 编排器 |
| Agent 编排器 | `ToolRegistry`、LLM 客户端、对话模型 | Agent 页面 |
| 前端 | 全部 API | — |

关键约束：分析、导出、Agent 均通过**训练记录服务**读统一模型，不得绕过它直查来源表或外部平台。

---

## 7. MCP 与后端的关系

- MCP 只存在于**适配器层**：每个数据源一个适配器，内部维护 MCP 客户端（连接、认证、工具发现、分页取数）。
- 适配器输出**原始记录**（保留平台原始字段），交给 `NormalizationService` 转换为统一模型，再由 `SyncService` 落库。
- 业务层、分析层、Agent 层**看不到 MCP**。新增平台 = 新增一个适配器，核心模块零改动。
- 协议与认证因平台而异，禁止假设 COROS 与 Garmin 相同。Garmin 已有用户本地第三方 MCP 环境线索，须只读核验后复用；COROS 官方开放情况仍待验证（详见 `03` §4–§5）。

---

## 8. Agent 与后端的关系

- Agent 编排器运行在后端进程内，通过 `ToolRegistry` 直接调用服务层函数（进程内调用，不做 HTTP 自调用）〔D-09〕，减少延迟与鉴权重复。
- 工具执行时携带当前用户上下文，服务层复用同一权限校验，模型无法指定他 user_id。
- 外部 MCP 工具**默认不暴露**给模型；如未来需要，必须显式注册、限定范围并做权限检查（见 `04` §10）。
- 模型输出只做语言组织与解释；结构化数据、图表配置、报告骨架均由工具生成。

---

## 9. 系统整体数据流

```
[手动 CSV/JSON] ─┐
[COROS MCP]    ─┼→ 适配器 Adapter → 原始记录(原始层)
[Garmin MCP]   ─┘                        │
                                        ▼
                            NormalizationService（字段映射/单位/时区/校验）
                                        │
                                        ▼
                     去重与关联（来源唯一键 + 跨平台匹配）
                                        │
                                        ▼
                        统一模型 Activity / ActivitySource / Lap / Stream（MySQL）
                                        │
                    ┌───────────────────┼───────────────────┐
                    ▼                   ▼                   ▼
            AnalysisService       Agent ToolRegistry    ExportService
            （口径统一计算）        （查询/统计/图表）      （CSV/JSON）
                    │                   │                   │
                    ▼                   ▼                   ▼
              前端图表/指标卡      Agent 回答+内嵌图表    导出文件
```

---

## 10. 运行与部署

| 方式 | 组成 | 适用 |
|---|---|---|
| 本地开发 | `uvicorn`（后端）+ `vite dev`（前端）+ 本地 MySQL | 日常开发、调试 |
| 容器化〔D-10〕 | Docker Compose：`mysql` + `backend` + `frontend`(nginx) | 一键部署、演示、交付 |

- 配置一律走环境变量（清单见 `06` §6）；提供 `.env.example`，不得提交真实密钥。
- 启动顺序：MySQL 就绪 → 迁移（`alembic upgrade head`）→ 初始化脚本（管理员/基础配置）→ 后端 → 前端。
- 必须提供：安装说明、启动命令、健康检查地址、常见故障排查（端口占用、数据库连接失败、迁移版本冲突）。
- 若当前环境无法运行某项技术（如 Docker 不可用），在 `ARCHITECTURE.md` 记录原因并给出可验证替代方案（例如本地裸跑 + 脚本初始化）。

---

## 11. 待验证清单（架构层）

| 项 | 状态 | 验证方式 | 未验证时的替代 |
|---|---|---|---|
| COROS 官方 MCP 协议/认证/工具 | ⚠待验证 | 查阅官方开放文档与账号权限说明 | 未证实可用前只保留适配器接口，不得宣称已接入 |
| Garmin 现有第三方 MCP 运行方式/协议 | 有用户提供的既有环境线索，需复测 | 只读检查现有服务并调用最小只读工具 | 复用真实接口；不可达时记录阻塞，不改动现有服务与凭证 |
| 运动轨迹底图服务可用性/合规 | ⚠待验证 | 实测瓦片源与配额 | 先用离线轨迹绘制（无底图） |
| 大模型供应商工具调用能力 | ⚠待验证 | 用最小 demo 验证 function calling 与流式 | 切换到已验证的兼容接口模型 |
