# ARCHITECTURE（实际实现架构）

> 本文件记录**已经写出来的代码架构**，不是设计稿。
> 与 `docs/01_TECH_ARCHITECTURE.md` 的设计不一致时，必须在此登记差异与原因。

**最后更新**：2026-11-16（Phase 1 结束后回填）

---

## 1. 实际目录结构

```
RunningData/
├── .env.example                  # 环境变量模板（真实 .env 不入库）
├── .gitignore
├── README.md                     # 安装 / 启动 / 验证 / 已实现与未实现
├── 内部项目记录  ARCHITECTURE.md  内部项目记录
├── docs/                         # 现行文档包（00/01/02/03/04/05/06 + phases + contracts）
│   └── contracts/{schema.sql, openapi.yaml}   # 字段与接口唯一事实源
├── scripts/
│   └── demo_phase1.sh            # 5 分钟复现脚本（迁移→seed→起服务→调端点→检查→测试）
├── backend/
│   ├── .venv/                    # 独立虚拟环境（Python 3.14.6）
│   ├── requirements.txt  pytest.ini  alembic.ini
│   ├── alembic/
│   │   ├── env.py                # 从 DATABASE_URL 注入，不硬编码
│   │   └── versions/32787f496365_initial_schema....py
│   ├── app/
│   │   ├── main.py               # 应用装配、请求 ID、结构化日志、统一异常
│   │   ├── api/v1/               # system / activities / analysis / data / sources / agent / profile / settings
│   │   ├── core/                 # config / db / errors / logging / context / crypto
│   │   ├── models/               # base + user + activity + source + agent（14 表）
│   │   ├── schemas/              # common / system / activity / user
│   │   ├── repository/           # activities / users / sync（全部首参 user_id）
│   │   ├── services/             # activities / normalization / sync / hr_zones
│   │   ├── adapters/             # base(契约) / manual / mock / coros / garmin
│   │   ├── tools/                # registry + builtin(activities_query)
│   │   ├── mcp/  agent/  jobs/   # 占位包，Phase 3/4 填充
│   │   └── ...
│   ├── scripts/                  # bootstrap_db / check_contracts / scan_repository_user_id / seed_dev
│   └── tests/                    # 54 个用例（含 fixtures/repository_violation 反例）
└── frontend/
    ├── package.json  package-lock.json  vite.config.ts  tsconfig*.json  .env.example
    └── src/{pages,features,components,charts,api,hooks,styles,router.tsx,App.tsx,main.tsx}
```

## 2. 实际技术栈与版本

| 层 | 实际使用 | 版本 | 与设计的差异 |
|---|---|---|---|
| 前端框架 | React | 19.3.1 | 无差异（设计未锁版本） |
| 构建工具 | Vite + TypeScript | Vite 8.3.8 / TS 7.0.2 | 无差异 |
| UI/图表 | Tailwind CSS v4 + ECharts 6 + Leaflet 1.9 | 4.3.5 / 6.1.0 / 1.9.4 | Tailwind 用 v4（`@tailwindcss/vite`，无 postcss 配置）；底图仍未接入（⚠待验证） |
| 后端框架 | FastAPI + Uvicorn | 0.163.1 / 0.54.0 | 无差异 |
| ORM/迁移 | SQLAlchemy + Alembic | 2.1.8 / 1.20.1 | 无差异 |
| 数据库 | MySQL（独立开发实例 127.0.0.1:3307） | MySQL 26.10.0 | 见 §4 D-01：系统实例不可用，改用同版本二进制的独立实例 |
| 数据处理 | Pandas / NumPy | 3.1.1 / 2.5.5 | 已安装，Phase 2 起使用 |
| 加密 | cryptography（AES-GCM） | 50.0.2 | 无差异 |
| Agent 框架/模型 | 未接入 | — | ⚠待验证 |
| MCP 客户端 | 未接入（仅适配器契约） | — | ⚠待验证 |
| 部署方式 | 本地裸跑（uvicorn + vite dev） | — | Docker 本轮未启用（D-10 允许按环境登记差异） |

## 3. 实际模块与关键文件

| 模块 | 关键文件 | 职责 | 备注 |
|---|---|---|---|
| 应用装配 | `backend/app/main.py` | 中间件、异常处理器、路由挂载 `/api/v1` | 统一错误体 `{code,message,detail,request_id}` |
| 配置 | `backend/app/core/config.py` | pydantic-settings，`.env` 读取，禁止硬编码密钥 | `DATABASE_URL` 默认值为占位符 |
| 数据库 | `backend/app/core/db.py` | 引擎（pool_pre_ping、显式池参数）、`get_db` 请求级会话 | 同步 Session，事务边界清晰 |
| 模型 | `backend/app/models/*.py` | 14 张表逐字段映射契约，含 unsigned/ENUM/JSON/索引/唯一/外键命名 | `Base.metadata` 供 Alembic 与契约校验使用 |
| 仓储 | `backend/app/repository/*.py` | 所有公开函数首参 `user_id`；软删除；分页计数 | 静态扫描 + 单元测试双重保证（D-21） |
| 标准化 | `backend/app/services/normalization.py` | 映射表注册、单位/时间/类型换算、校验告警、`record_hash` | 未核实来源抛错而不猜字段 |
| 同步 | `backend/app/services/sync.py` | `run_sync` 唯一入口；行锁互斥；任务状态机；事件日志 | `_execute` 为 Phase 2/3 填充点 |
| 导入预览 | `backend/app/services/import_{parser,mapping,service}.py` | 格式/编码/分隔符解析 → 表头映射（复用别名表）→ 只读预览；不建任务、不写库（D-10） | 执行与入库属 P2-T3，复用同一解析/映射 |
| 适配器 | `backend/app/adapters/*` | `SourceAdapter` 契约；Manual/Mock 可用；COROS/Garmin 占位 | Garmin 记录既有环境事实但不自称可用 |
| 工具注册 | `backend/app/tools/registry.py` + `builtin.py` | 注册/列举/执行/审计；`activities_query` | 进程内调用服务层（D-09） |
| 契约校验 | `backend/scripts/check_contracts.py` | 4 类比对，阻断项>0 即退出码 1 | 已做"注入漂移能被发现"的自测 |
| 签名扫描 | `backend/scripts/scan_repository_user_id.py` | AST 扫描仓储公开函数首参 | 自带反例 fixture 自测 |
| 前端壳 | `frontend/src/components/AppShell.tsx` + `router.tsx` | 七模块导航 + 训练详情 + 404 | 后端未连接时明确显示"后端未连接"，无兜底数字 |

## 4. 与设计的差异登记

| 编号 | 设计（01 文档） | 实际实现 | 差异原因 | 影响 | 处理 |
|---|---|---|---|---|---|
| D-01 | 使用本机 MySQL 服务 | **长期使用**同一套 MySQL 26.10 二进制在 `127.0.0.1:3307` 起的独立开发实例，数据目录在仓库外 `<MYSQL_DATA_DIR>\mysql-data`，专用应用账户 `runnerdata`（D-26） | 系统实例 `my.ini` 无读权限、非管理员；用户提供的 root 密码实测被拒（1045），且用户已明确暂不切换 3306 | 开发库与系统实例彼此隔离；数据卷不进仓库 | 技术路线不变（仍是 MySQL 26.10）；`scripts/switch_mysql.sh` 保留备用 |
| D-07 | 契约未声明 `imported_files` 外键 | 契约、模型、迁移 `0002_file_user_fk` 三处同步补 `fk_file_user → users(id) ON DELETE CASCADE` | 其余业务表都有 user 外键，缺一列会产生孤儿导入记录（T-05，用户授权"其他按你的来"） | 删除用户时导入记录级联清理 | 已通过 upgrade/downgrade 往返与契约六项检查 |
| D-08 | 未规定开发数据卷位置 | MySQL 数据目录放在仓库外 `<MYSQL_DATA_DIR>` | 211 MB 数据卷放进项目会让工作区混乱、也不应进版本库 | 仓库体积保持轻量；`.gitignore` 仍保留 `.dev/` 兜底 | 迁移后已复验连通性与全部测试 |
| D-09 | Phase 2 设计本就"不连接任何 MCP" | 范围锁定：`app/mcp/`、`GarminMCPAdapter`、`CorosMCPAdapter` 在 Phase 2 保持占位，不写实现、不读 Token（D-27/D-28） | 用户决策：Phase 2 只做手动导入闭环；Garmin 的 stdio 复测推到 Phase 3 首项 | Phase 2 交付不依赖任何外部服务，可在离线环境复现 | Phase 3 从"stdio 列工具 + 取一条真实活动"开始 |
| D-10 | 导入预览的落点与边界 | `ImportService` 只做"解析 → 映射 → 预览"编排，**只读**（仅查 `user_profiles.timezone` 与 `sync_jobs`），不建 SyncJob、不写 `activities`；单位未确认时拒绝换算而不是默认公里；`mapping` 走请求内 JSON（`fields`/`units`/`tz_offset_min`，空串=取消映射），零契约改动；映射模板先存本机浏览器 | 预览必须可反复调用且无副作用；契约未声明单位字段，`issues` 是唯一可用表达位置；数据库无模板表 | 预览与执行共用同一解析/映射代码路径，T3 直接接管道；模板换机丢失属已知限制（Q-06） | 详见 `docs/design/P2-T1_import_parse_preview_design.md` §3/§10 |
| D-02 | Tailwind 配置未指定版本 | Tailwind v4（`@tailwindcss/vite` + `@theme` 设计令牌），无 `tailwind.config.js`/postcss | v4 为当前稳定主流做法，配置更少 | 设计令牌集中在 `frontend/src/styles/index.css` | Phase 2 若需 v3 插件生态再评估 |
| D-03 | 契约仅声明核心端点 | `openapi.yaml` 追加 11 个本阶段实际落地路径 + `NotImplemented` 响应 | 契约先行要求"实现 ⊆ 契约"，否则路由检查会失败；追加而非修改既有语义 | 契约更完整，前端可直接照契约对接 | 已在 `docs/changelog/CHANGELOG_v1.5.md` 记录 |
| D-04 | Phase 1 文档 §2.11 工具名 `query_activities` | 实际注册 `activities_query` | `00_PROJECT_MASTER.md` D-17 是用户已确认决策，命名以 D-17 为准 | 无功能差异 | 建议后续把阶段文档里的旧名改为 `activities_query`（待用户确认后改文档） |
| D-05 | 未指定 `/system/version` 字段 | 返回 `name/version/api_version/env/python/contract` | 便于验收时证明运行的契约版本 | 无 | 已写入契约 |
| D-06 | 设计未指定 Alembic downgrade 策略 | 首版迁移 downgrade 只删表、不单独删索引 | MySQL 禁止删除被外键引用的索引（实测报 1553） | 回滚语义不变（14 表 → 0 表） | 迁移文件内已注释说明 |

## 5. 关键技术决策

| 决策 | 理由 | 备选方案 | 风险 |
|---|---|---|---|
| 同步 Session + 显式事务边界 | 事务语义清晰，跨表写入（job+events+activities）好控制 | async SQLAlchemy | 高并发下吞吐略低；本项目为单用户 MVP，可接受 |
| 契约校验脚本自研（不引 openapi-spec-validator） | 需要"模型↔实表↔契约↔路由"四方比对，通用校验器只覆盖其中一项 | 组合第三方库 | 规则需随契约演进维护 |
| 未实现端点返回 501 + `NOT_IMPLEMENTED` | 不允许伪造成功；前端能区分"未实现"与"无数据" | 返回空结构 200 | 前端需按 501 显示占位提示（已在页面注明 Phase 2） |
| Enum 用 `mysql.ENUM` + `TINYINT(1)` 原样映射 | 与 `schema.sql` 逐字段一致，契约校验零漂移 | 用 `Boolean`/`String` 再转换 | 代码略啰嗦，但与契约 1:1 |
| 测试库独立（`runnerdata_test`）+ 每例 TRUNCATE | 不污染开发数据，且顺带验证迁移可重复执行 | 事务回滚隔离 | 测试串行执行，牺牲一点速度 |

## 6. 已知架构债务

| 项 | 说明 | 计划 |
|---|---|---|
| 前端主 chunk 1.61 MB（gzip 525 kB） | ECharts 全量 + Leaflet 同入口 | Phase 2 按需注册 + 路由级动态 import |
| `app/mcp/`、`app/agent/`、`app/jobs/` 为空包 | 占位，未实现 | Phase 3/4 填充 |
| ToolRegistry 审计仅内存 + 日志 | `agent_tool_calls` 表已建但未写入 | Phase 4 接 Agent 时落库 |
| 同步互斥依赖 MySQL 行锁 | 单实例前提（D-02） | 多实例前引入外部锁 |
| 分析仍 501；导入预览已实现，执行/导出/质量仍 501 | Phase 2 分批实现 | P2-T2/T3（执行与入库）、T12（导出）、T10（质量）；分析见 T6 |
| `imported_files.user_id` 缺外键 | **已关闭（T-05）**：迁移 `0002_file_user_fk` 已补 `fk_file_user`，契约/模型/迁移同步 | — |
| 映射模板仅存本机浏览器；预览只扫前 2000 行 | 无模板表/端点（不擅自加契约）；超长文件预览不全量换算 | Q-06 待确认；T3 执行阶段全量校验 |

---

## 7. 契约门禁方案比较（F-10 / T-17，未实施，待批准）

**背景**：现有 `backend/scripts/check_contracts.py` 六项检查全部只覆盖"契约 ↔ 后端 ↔ 数据库"，
不校验前端类型，因此 `DataSourceStatus` 7 值（F-01）与 `VersionResponse` 形状（F-02）在
"六项全 PASS"下仍然漏过。以下两种补齐方案并列，**均未实施**（用户要求先比较成本与收益）。

| 维度 | 方案 A：脚本内加"前端类型比对" | 方案 B：引入 `openapi-typescript` 生成前端类型 |
|---|---|---|
| 做法 | 在 `check_contracts.py` 增一项 `frontend_vs_contract`：解析 `frontend/src/api/types.ts` 的 `export type/interface`，与 OpenAPI 枚举/字段做比对；失败即退出码 1 | 用 `openapi-typescript` 从 `openapi.yaml` 生成 `src/api/generated/schema.d.ts`，业务代码改用生成的类型；CI 跑 `git diff --exit-code` 确认生成结果与提交一致 |
| 新增依赖 | 无（复用已装的 `pyyaml`；解析 TS 用正则/轻量状态机） | 新增 devDependency（`openapi-typescript`）+ `package.json` 脚本 + 生成物进版本库 |
| 一次性工作量 | 约 2–3 人时（含 TS 解析边界、类型名映射表、反例自测） | 约 1–2 人时（跑生成、改 import、配 npm script） |
| 长期维护成本 | 中：契约新增 schema/枚举时需要维护"契约名 → TS 名"映射；解析器要容忍 TS 写法差异 | 低：类型永远由契约生成，无手工映射；升级需跟进工具版本与生成风格变化 |
| 检出能力 | 能覆盖**枚举值、字段名、可选性**（手写比对规则决定深度） | 覆盖**全部** schema/字段/枚举/必填，精度最高；还能消除手写类型本身 |
| 失败信息 | 自定义中文提示，可直指"契约第 N 行 vs types.ts 第 M 行" | 标准 `diff`，定位到生成文件行号，可读性略差 |
| 对现有代码的影响 | 零（只加检查脚本，不动前端） | 中：`types.ts` 逐步替换为生成类型，`Activity`/`Page` 等手写类型要迁移，至少改动 5–8 个文件 |
| 与项目约束的契合 | 契合"零新依赖 + 证据三元组"的既有风格；与六项检查同一套输出格式 | 契合"契约唯一事实源"（D-20）的极端形态，但对 Phase 2 交付节奏有冲击 |
| 风险 | 自研解析器可能出现"假阴性"（TS 写法变化导致漏检），需反例自测兜底 | 生成物与手写类型并存期易混淆；工具大版本升级可能引发全量 diff |
| 适用时机 | Phase 2 可以立刻加，成本可控 | 更适合前端类型规模扩大后（如 Phase 3 数据源页 + Phase 4 工具 Schema 到位）再切换 |

**当前倾向（未决）**：Phase 2 先用方案 A（零依赖、能进 CI、立刻堵住 F-01/F-02 这类漂移），
把方案 B 记为 Phase 3 的类型治理选项。**最终由用户决定，未批准前不修改检查脚本、不新增依赖。**


## 8. 生日版本（多用户）架构缺口与增补方案（2026-11-16 登记，未实施）

> 本节只登记**尚不存在**的架构部分与增补方案；§1–§7 已覆盖的内容（适配器契约、NormalizationService、仓储 `user_id` 纪律、凭证 AES-GCM、同步任务骨架）**不在此重复**。
> 目标与范围见 `内部留存资料`；本节不代表任何实现授权。

### 8.1 缺口清单（对应计划 §4.3）

| # | 缺口 | 现状事实 | 影响 |
|---|---|---|---|
| G-1 | 身份层 | `api/v1/deps.py → get_user_context()` 恒返回 `DEFAULT_USER_ID=1`；无 `/auth/*`；`users.password_hash` 可空且无人写入 | 多用户无法成立；所有业务页都缺"当前用户" |
| G-2 | 会话层 | 无 Cookie / JWT / 会话表；前端请求不带凭证 | 无法区分设备与用户；退出、失效、重放均无定义 |
| G-3 | 外部鉴权（COROS） | 无 OAuth 客户端、无 `state`/PKCE、无回调端点、无令牌刷新/撤销 | 拿不到真实数据（生日版本核心） |
| G-4 | MCP 客户端层 | `app/mcp/` 为空包；`requirements.txt` 无 MCP 依赖；`adapters/coros.py`/`garmin.py` 仅占位 | 无法 `tools/list`、无法调用工具 |
| G-5 | 入库管线 | `SyncService._execute()` 抛 `PIPELINE_NOT_IMPLEMENTED` | 两源数据都进不了库 |
| G-6 | 部署层 | 无生产进程管理/反代/TLS/备份；`.env.example` 缺 `APP_SECRET_KEY`；无项目内 Dockerfile/compose | 只能本机裸跑，无法给朋友使用 |
| G-7 | 隔离验证 | 双账号单测存在，但**无真实双用户环境**跑过 | "隔离成立"仍属未经真实验证 |

### 8.2 增补方案（最小改动优先）

| 缺口 | 方案 | 是否动表结构 | 代价 |
|---|---|---|---|
| G-1/G-2 | 保持 `get_user_context()` **签名不变**，内部改从会话 Cookie 解析 `users.id`；密码用 stdlib `hashlib.scrypt` 写入既有 `password_hash` 列；会话默认"签名 Cookie"（备选"会话表"，见计划 Q-B02） | 签名 Cookie 方案：**否**；会话表方案：新增 1 表 + 1 迁移 | 小 / 中 |
| G-3 | 后端直连 `https://mcp.coros.com/mcp`：`authorize → callback → token`（PKCE S256），令牌 JSON 加密进 `data_sources.credentials_enc`；`data_sources` 落一行，状态机沿用契约 8 态 | **否**（复用既有列） | 中 |
| G-4 | 新增 `app/mcp/client.py`（JSON-RPC over HTTP + Bearer + `initialize`/`tools/list`/`tools/call`），适配器只经它访问；**不建独立服务**（计划 §6.3 已比较） | 否（新增文件） | 中 |
| G-5 | 在 `SyncService` 内实现"取数 → 标准化 → 去重 → 入库 → 统计"，复用既有行锁与 `sync_events`；`import` 执行链路后续复用同一管线 | 否（`checkpoint` JSON 承载游标） | 中 |
| G-6 | 单机拓扑：Nginx(TLS, 静态) + uvicorn(systemd) + MySQL(仅本机)；密钥走环境变量；每日 dump + 恢复演练 | 否 | 小 |
| G-7 | 用两个真实账号 + 两台设备做端到端验收，证据落 `内部留存资料`；不达标不得宣称"多用户可用" | 否 | 小 |

### 8.3 与既有架构原则的对齐检查

| 原则 | 是否仍然成立 | 说明 |
|---|---|---|
| D-20 契约唯一事实源 | 成立 | 新增 `/auth/*` 与 COROS 授权端点须先写进 `openapi.yaml`，否则 `check_contracts.py` 路由检查会失败（这是门禁，不是 bug） |
| D-21 仓储首参 `user_id` | 成立 | 身份来源改变，仓储签名不动 |
| D-02 行锁单实例 | 成立 | uvicorn 保持单实例（1–2 worker 亦在单进程内，行锁有效） |
| D-04 凭证 AES-GCM | 成立 | OAuth 令牌沿用同一加密服务 |
| D-22 真实接入优先 | 成立 | COROS 必须真实授权；模拟仅用于异常注入 |
| D-06 定时同步默认关闭 | 成立 | 生日版本不实现调度器 |
| 前端不碰凭证 | 成立 | 令牌只在后端解密与使用；前端只见状态与掩码 |

### 8.4 明确不做（架构层）

- 不引入消息队列、缓存层、微服务拆分、独立 MCP 网关进程（2 用户规模无必要）。
- 不引入新的 ORM/认证框架（避免技术栈漂移与迁移成本）。
- 现有 Garmin 部署和凭据应在用户指定的本机目录内独立管理。

---

## 9. 新方向指针（2026-11-16 第二次调整）

> §1–§8 记录的是**已写出的代码与旧目标下的缺口**，保持原貌。本节只说明"目标架构已变更，代码架构的演进方向以新文档为准"。

| 项 | 旧（§1–§8） | 新（权威） |
|---|---|---|
| 产品形态 | 云端多用户 Web | **Windows 本地桌面应用**（启动器 + 回环端口） |
| 数据库 | MySQL 单栈 | **SQLite 优先评估**（实测 11/14 表不可编译，待批） |
| Agent | Phase 4 后置 | **核心系统**，工具/记忆/计划三层 |
| 交付 | Nginx + 生产库 | 打包 exe + Inno Setup + 本地数据目录 |
| 缺口登记 | §8 G-1～G-7 | 由 `docs/audit/PROJECT_FULL_AUDIT.md` 的 R1–R7 取代 |

- **目标架构**：`docs/architecture/RUNNERDATA_TARGET_ARCHITECTURE.md`
- **Agent 设计**：`docs/agent/AGENT_ARCHITECTURE.md`
- **交付方案**：`内部留存资料`
- **阶段路线**：`内部留存资料`

**不变的部分**：分层（API→Service→Repository）、`user_id` 作用域、适配器/统一模型、契约门禁、错误体与脱敏、导入预览只读原则——这些在新方向下继续有效，不需要重写。

**Agent 侧已决策（2026-11-16）**：Q-B01～Q-B06 全部定稿（编排方式、模型抽象与云端传输、记忆 7 表、计划两级、同步二次确认、十类档案字段），设计见 `docs/agent/AGENT_ARCHITECTURE.md`；**尚无任何对应实现**（`app/agent/` 仍为空包）。
