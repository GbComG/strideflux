# 02 · DATA_MODEL — 数据模型与数据处理规范

**定位**：统一训练数据模型、导入清洗、去重与关联、实体关系、导出与数据质量、统计指标口径。
**核心目标**：保证训练数据在长期积累中的**准确性、完整性、可追溯性**。
**单向定义原则**：指标口径、去重规则、单位标准只在本文件定义，其他文档引用不重述。

---

## 1. 统一训练数据模型

所有来源的数据最终转换为同一个内部标准格式（`Activity` + 子表），业务、分析、Agent 只读这一层。

### 1.1 核心字段

| 字段 | 类型 | 单位/格式 | 说明 | 必填 |
|---|---|---|---|---|
| `id` | bigint PK | — | 训练记录 ID（系统生成） | 是 |
| `user_id` | bigint FK | — | 数据归属，所有查询必须带 | 是 |
| `activity_type` | varchar | 枚举 | 运动类型（跑步/骑行/游泳/力量/其他…），以来源提供为准 | 是 |
| `started_at` | datetime | UTC，另存 `tz_offset_min` | 训练开始时间 | 是 |
| `duration_s` | int | 秒 | 总时长（elapsed），见 §9 口径 | 是 |
| `moving_duration_s` | int | 秒 | 有效运动时长，来源缺失时置空（不得用 elapsed 冒充） | 否 |
| `distance_m` | decimal(12,2) | 米 | 距离 | 是 |
| `avg_pace_s_per_km` | decimal(8,2) | 秒/公里 | 平均配速，派生字段（§9） | 派生 |
| `best_pace_s_per_km` | decimal(8,2) | 秒/公里 | 最快配速（来源提供时保留） | 否 |
| `avg_hr` / `max_hr` | smallint | bpm | 平均/最大心率 | 否 |
| `elevation_gain_m` / `elevation_loss_m` | decimal(8,2) | 米 | 累计爬升/下降 | 否 |
| `calories` | int | kcal | 消耗 | 否 |
| `title` / `note` | varchar/text | — | 用户可编辑标题与备注 | 否 |
| `is_simulated` | boolean | — | 是否为模拟数据（**强制字段**） | 是 |
| `is_manual_edited` | boolean | — | 是否存在用户手动覆盖字段 | 是 |
| `source_count` | smallint | — | 关联来源记录数 | 派生 |
| `raw_extras` | json | — | 平台独有字段（见 §1.3） | 否 |
| `created_at` / `updated_at` | datetime | UTC | 创建/更新时间 | 是 |

> **模拟数据强约束**：`is_simulated = true` 的记录在列表、详情、Dashboard、分析、Agent 结果中必须显示"模拟数据"标识；统计时默认排除或单列，禁止与真实数据混算后不区分呈现。

### 1.2 子表

| 表 | 关键字段 | 说明 |
|---|---|---|
| `activity_laps` | `activity_id`, `lap_index`, `distance_m`, `duration_s`, `avg_pace`, `avg_hr`, `max_hr`, `elevation_gain_m` | 分段/计圈数据 |
| `activity_streams` | `activity_id`, `stream_type`(gps/pace/hr/elev/cadence), `sample_index`, `t_offset_s`, `value`, `lat`, `lon`, `altitude_m` | 采样序列；GPS 用 lat/lon，其他用 value |

> `activity_streams` 为存储曲线与轨迹的结构化方案；原始任务书要求"GPS 轨迹/分段数据/配速曲线/心率曲线/海拔曲线"，未规定存储方式，此方案满足要求且便于按需抽稀返回〔D-11〕。

### 1.3 平台独有字段

不得因为统一而丢弃平台独有数据：统一必填字段进主表，独有字段进 `raw_extras`（JSON），原样保留键名与单位，并在 `02 §10` 记录字段来源。查询时可按需展开，但不得让主表字段语义被平台差异污染。

### 1.4 用户生理基线（`user_profiles`）〔D-18〕

心率类分析（区间分布、区间时长占比、强度结构）依赖用户基线，缺了只能输出平均值，等于没做。

| 字段 | 用途 | 缺省行为 |
|---|---|---|
| `hr_max` | 最大心率，按百分比公式切分区间 | 缺失时区间计算返回 `409`，前端引导完善 |
| `hr_rest` | 静息心率，Karvonen 法需要 | 缺失时回退 `percent_max` 模型 |
| `hr_lthr` | 乳酸阈心率，LTHR 模型需要 | 未配置时不得使用 `lthr` 模型；提示补充或选择其他模型 |
| `hr_zone_model` | `percent_max` / `karvonen` / `lthr` / `manual` | 默认 `percent_max` |
| `hr_zones_json` | 五区上下界（手动或生成后固化） | 未固化时按模型实时推导，不落库 |
| `weight_kg` / `height_cm` / `birth_year` | 身体指标档案；在设置页查看和维护，可供有明确依据的分析使用 | 缺失时不推算、不编造；日常 Dashboard 与训练列表默认不展示 |
| `timezone` | IANA 时区标识（如 `Asia/Shanghai`），用于自然日/周统计与本地时间展示 | 未配置时采用系统明确提示的默认时区，不静默猜测 |
| `custom_activity_types` | 用户自定义训练类型映射 | 未设置时用内部枚举 |
| `preferred_units` / `week_start` / `exclude_simulated` | 展示与统计口径 | 公制 / 周一 / 排除模拟数据 |

**展示原则**：身体指标属于分析基础数据，完整保存在 `user_profiles`；统一通过「系统设置 → 身体指标」查看和维护。日常训练数据页面只在计算结果确有必要时展示分析结论，不重复展示身高、体重、出生年份等个人指标。

**计算前置条件**：`percent_max` 需要 `hr_max`；`karvonen` 需要 `hr_max` 与 `hr_rest`；`lthr` 需要 `hr_lthr`；`manual` 需要有效的 `hr_zones_json`。缺少对应指标时返回可理解的不可计算原因，不得静默切换算法或伪造区间。

规则：区间默认按最大心率百分比（Z1 50–60%、Z2 60–70%、Z3 70–80%、Z4 80–90%、Z5 90–100%），具体边界可被 `hr_zones_json` 覆盖；任何区间统计必须随结果返回所用模型与边界。

---

## 2. CSV / JSON 导入

### 2.1 流程

```
上传文件 → 格式检查 → 解析（编码/分隔符/嵌套结构） → 字段映射（自动 + 手动）
→ 预览（前 20 行 + 映射结果 + 问题行） → 校验（规则见 §5） → 清洗（§4）
→ 去重与关联（§6） → 入库（分批） → 结果统计 → 错误反馈
```

### 2.2 格式要求

| 项 | CSV | JSON |
|---|---|---|
| 编码 | UTF-8（含 BOM 兼容）；GBK 需提示或自动识别 | UTF-8 |
| 结构 | 首行为表头；`,` 或 `;` 分隔 | 顶层为数组，或 `{data:[...]}`/`{activities:[...]}` |
| 必需列 | 至少具备时间、距离、时长（三者缺失则整体不可导入） | 同左 |
| 时间格式 | `YYYY-MM-DD HH:MM:SS`、ISO 8601、Unix 秒/毫秒 | 同左 |
| 单位 | **必须由用户确认**（米/公里、秒/`mm:ss`） | 同左 |

### 2.3 字段映射

- 提供映射模板（保存后复用），支持别名表：`date/time/start_time/开始时间` → `started_at`。
- 无法自动识别的列进入"未映射"，用户可手动指定或忽略。
- 映射结果必须可预览、可撤销；映射变更后重新校验。

### 2.4 导入结果

返回：总数 / 成功 / 失败 / 跳过（重复）/ 新建 Activity / 合并到已有 Activity；每个失败行给出**行号 + 字段 + 原因**。

---

## 3. 原始数据与标准化数据分层

| 层 | 内容 | 特性 | 用途 |
|---|---|---|---|
| **原始层** | `imported_files`（文件元信息）、`activity_sources.raw_payload`（来源原始记录） | 只写不改、可追溯 | 排查映射/同步/清洗问题；重新标准化 |
| **标准层** | `activities` / `activity_laps` / `activity_streams` | 统一字段、统一单位 | 全部业务查询与统计 |
| **计算层** | 派生指标（**默认实时计算，暂不落快照表**；数据量显著增长后再评估）〔D-03〕 | 可重算、可追溯口径 | 分析与报表 |

规则：标准层可随时由原始层重新生成；原始层不得被用户编辑覆盖；用户编辑只作用于标准层，并置 `is_manual_edited`。

---

## 4. 数据清洗

| 规则 | 处理 |
|---|---|
| 单位归一 | 距离→米；时长→秒；配速→秒/公里；海拔→米；心率→整数 bpm |
| 时间归一 | 本地时间 + 时区 → UTC 存储；保留 `tz_offset_min` |
| 配速一致性 | `avg_pace ≈ duration/distance`；偏差 > 20% 标记 `pace_mismatch` 告警 |
| 心率区间 | 有效范围 30–240 bpm（含边界）；越界值保留原值并记录告警，不参与常规统计，不截断/取整成有效值 |
| 距离有效性 | `distance_m > 0`；短于 100 m 且时长 < 60 s 视为无效记录（可配置） |
| 时间有效性 | 不允许晚于当前时间 + 1 天；早于 2000 年视为异常 |
| 空值策略 | 缺失即空，**不插值、不补零、不估算**（VO2Max 等无来源指标一律不造数） |
| 重复行 | 同文件内完全相同的行合并计入"跳过" |
| 类型归一 | 平台运动类型映射到内部枚举；无法映射时保留原始字符串 + `other`，**不得仅凭距离/配速推断类型** |
| 轨迹清洗 | 丢弃时间倒退、坐标 (0,0)、跳跃 > 1 km/单点的异常点，并记录剔除数量 |

---

## 5. 数据校验

分三级，全部产出结构化告警（`level`: error / warning / info）：

| 级别 | 含义 | 行为 |
|---|---|---|
| error | 缺关键字段、类型错误、无法解析 | 该行不导入，计入失败 |
| warning | 数值越界、配速不一致、异常轨迹 | 导入但标记，前端可见 |
| info | 单位已自动换算、时区已推断 | 导入并记录 |

校验项：必填缺失、数值类型、范围、单位合理性、时间顺序、分段时长之和与总时长偏差、采样点数与时长匹配。统一模型以 `started_at + duration_s` 表示结束时刻；如来源提供 `ended_at`，用于校验并计算时长，不单独持久化，除非后续需求要求保留来源原始结束时间。

---

## 6. 去重与跨平台关联

### 6.1 来源级唯一（幂等基础）

- `activity_sources` 唯一约束：`(user_id, source_type, source_record_id)`。重复同步/重复导入命中该键时执行 **upsert**（更新原始载荷与字段），不新增记录。
- 手动导入无平台 ID 时，使用内容指纹 `record_hash = sha256(user_id + started_at + distance_m + duration_s + activity_type)` 作为 `source_record_id` 的替代键〔D-14〕。

### 6.2 跨平台关联（同一次训练多来源）

**禁止只按日期去重**（同一天可能多次训练）。判定流程：

1. **候选生成**：同 `user_id`，`started_at` 相差 ≤ 15 分钟，`distance_m` 相对差 ≤ 3%，`duration_s` 相对差 ≤ 5%，`activity_type` 兼容。
2. **打分**：时间接近度、距离差、时长差、心率相似度加权（权重可配置，默认时间 0.4 / 距离 0.3 / 时长 0.2 / 心率 0.1）。
3. **决策**：得分 ≥ 0.85 → 合并为同一 `Activity`，新增一条 `ActivitySource`；0.6–0.85 → 标记"疑似重复"，进人工确认队列，不自动合并；< 0.6 → 视为不同训练。
4. **可撤销**：提供"拆分来源"操作，误合并不允许手工改数据库。

阈值与权重为**默认值〔D-05〕（0.85 / 0.6，权重 0.4/0.3/0.2/0.1）**，必须集中配置，不得散落硬编码。

### 6.3 冲突处理（同一 Activity 多来源字段不一致）

| 场景 | 规则 |
|---|---|
| 字段均有值且不同 | 按来源优先级取值：用户手动编辑 > 手动导入 > 用户指定主数据源 > 平台默认优先级；其余值保留在来源记录中可查 |
| 一方缺失 | 取有值的一方 |
| 用户已手动编辑 | **永不自动覆盖**，仅提示"来源数据已变化，是否查看" |
| 冲突不可判定 | 保留两值，前端标注"来源存在差异" |

任何自动覆盖动作必须写入变更记录（字段、旧值、新值、来源、时间），保证可追溯。

---

## 7. 数据库实体与关系

```
users 1 ──< data_sources 1 ──< sync_jobs 1 ──< sync_events
  │                │
  │                └──< imported_files
  │
  ├──< activities 1 ──< activity_sources >── data_sources
  │         │
  │         ├──< activity_laps
  │         └──< activity_streams
  │
  └──< agent_conversations 1 ──< agent_messages 1 ──< agent_tool_calls
```

| 实体 | 职责 | 关键约束 |
|---|---|---|
| `users` | 用户与鉴权主体 | 唯一 `username/email`；MVP 可单用户，但保留表与 `user_id` 贯穿 |
| `user_profiles` | 生理基线：心率区间、单位、周起始日 | 与 `users` 一对一；`hr_max` 是区间分析前置条件〔D-18〕 |
| `activities` | 统一训练记录 | `(user_id, started_at)`、`(user_id, activity_type, started_at)` 索引 |
| `activity_sources` | 来源记录（平台/导入） | 唯一 `(user_id, source_type, source_record_id)`；`(activity_id)` 索引 |
| `activity_laps` | 分段 | `(activity_id, lap_index)` 唯一 |
| `activity_streams` | 采样序列 | `(activity_id, stream_type, sample_index)` 唯一 |
| `data_sources` | 数据源配置 | 唯一 `(user_id, source_type, name)`；凭证加密列 |
| `sync_jobs` | 同步任务状态与统计 | `(data_source_id, started_at)` 索引；状态机见 `03` §8 |
| `sync_events` | 同步日志明细 | `(sync_job_id, created_at)` 索引；不含明文凭证 |
| `imported_files` | 导入文件元信息 | 保存文件名、大小、hash、映射模板、结果统计 |
| `agent_conversations` | 会话 | `(user_id, updated_at)` |
| `agent_messages` | 消息 | `(conversation_id, created_at)`；含 role、content、结构化载荷 |
| `agent_tool_calls` | 工具调用审计 | `(message_id, created_at)`；工具名、参数摘要、结果摘要、耗时、状态 |

> `activity_sources` 对应重构任务书"训练记录与外部来源记录合理分离建模"〔补〕；`sync_jobs` + `sync_events` 承接原始文档 `DataSyncLog` 的"任务状态 + 明细日志"双重职责〔D-12〕；其余实体与原始文档清单一致，命名可调整但语义不得缺失。

**全局约束**：用户数据隔离（所有业务表带 `user_id` 或经外键可归因）、主外键完整、唯一性约束、常用查询索引、迁移可回滚、删除行为明确（默认软删除，物理删除需显式操作并留审计）。

> 本节的表名、字段、索引以 `docs/contracts/schema.sql` 为最终事实源；文档与契约冲突时以契约为准并回改文档〔D-20〕。

---

## 8. 数据导出

- 支持 CSV 与 JSON 两种格式；范围可为全部 / 时间区间 / 筛选结果 / 单次训练。
- 导出字段包含：统一字段 + 来源类型 + `source_record_id` + 创建/更新时间 + `is_simulated` 标识。
- 导出多来源合并记录时，附 `sources` 数组（平台、原始 ID、同步时间），保留溯源。
- 大批量导出采用流式写出，避免一次性载入内存。

---

## 9. 训练统计指标的计算口径

**本表是全项目唯一口径定义处。** 前端、分析服务、Agent 工具必须引用同一实现，不得各算一套。

| 指标 | 口径 | 说明 |
|---|---|---|
| 累计跑量 | `SUM(distance_m)`，`activity_type ∈ 跑步类`，默认排除 `is_simulated` | 时间范围由查询条件决定 |
| 近期跑量 | 同累计，限定时间窗（7/30/90 天、本月、本年、自定义） | 自然日按用户时区切分 |
| 训练次数 | `COUNT(DISTINCT activity_id)` | 合并后的记录计 1 次，不按来源计数 |
| 总运动时长 | `SUM(moving_duration_s)`，缺失时回退 `duration_s` 并标记口径 | 二者混用必须在结果中说明 |
| 平均配速（加权） | `SUM(duration_s) / SUM(distance_m)`，换算秒/公里 | **默认口径〔D-15〕**，长距离权重更高 |
| 平均配速（单次算术均值） | `AVG(avg_pace_s_per_km)` | 仅用于"平均每一次"语义，必须明确标注 |
| 平均心率 | `Σ(有效 avg_hr × duration_s) / Σ(有效 avg_hr 活动的 duration_s)`；活动总耗时加权 | 有效范围 30–240 bpm（含边界）；缺失或越界活动从分子、分母同时排除；不得对空值按 0 计或返回 0 bpm |
| 心率覆盖率（活动级摘要） | `Σ(具有有效 avg_hr 活动的 duration_s) / Σ(全部统计活动的 duration_s)`，返回 0–1 比率 | 缺失心率活动仍进分母，越界活动不进分子；是**活动摘要覆盖率**，不是采样级覆盖率；无活动或总耗时无有效值时为 `null` |
| 最大心率 | `MAX(max_hr)`，仅纳入 30–240 bpm（含边界） | 单次与区间均适用；平均心率异常不等于最高心率异常，各字段独立判断 |
| 日跑量 | 按自然日（用户时区）分组 `SUM(distance_m)` | 无训练日不补 0，趋势图以断点表示 |
| 周跑量 | 按 ISO 周（周一为起点，用户时区）分组 `SUM(distance_m)` | 跨年周以 ISO 周编号为准 |
| 月跑量 / 年跑量 | 按自然月/自然年分组 | 同上 |
| 训练类型分布 | 按 `activity_type` 计数与距离双维度 | 类型以来源/用户设置为准 |
| 训练频率 | 单位时间内的训练次数（默认每周） | 可切换为"周内有训练的天数" |
| 配速趋势 | 时间序列 `avg_pace_s_per_km`（或加权值），支持日/周/月聚合 | 聚合方式必须随结果返回 |
| 心率趋势 | 时间序列 `avg_hr`，同上 | 同上 |
| 心率—配速关系 | 散点（x=配速，y=平均心率），可按训练类型着色 | 不下"因果"结论 |
| 爬升 | `SUM(elevation_gain_m)` | 缺失来源不估算 |
| 配速一致性 | 单次 `avg_pace` 与 `duration/distance` 偏差 | 用于数据质量而非成绩展示 |
| 心率区间分布 | 按 `user_profiles` 基线把采样心率落入 Z1–Z5，统计各区间时长与占比 | 需采样流与基线；缺一即返回"不可计算"及原因〔D-18〕 |
| 区间时长占比 | 各区间秒数 / 有效采样总秒数 | 区间边界必须随结果返回 |
| 分段配速 | 每公里/每圈配速（由 `activity_laps` 或采样流切分） | 分段缺失时只给整体配速，不估算 |
| 配速分布 | 采样配速落入区间的时长占比（直方/堆叠条） | 依赖采样流 |
| 个人最佳（PB） | 最长距离、各标准距离（5K/10K/半马等）的最快用时 | 需采样或分段支撑；无支撑时标注"数据不足"而非估算 |
| 训练日历 | 按日聚合训练次数与距离，供日历热力图 | 派生指标，无训练日留空不补 0 |

**明确不支持（除非具备可靠来源或明确算法）**：VO2Max、训练负荷（TSS/TRIMP）、训练状态/恢复度、跑步功率。无来源或无算法时前端显示"暂不支持"，不得估算或占位造假。

若后续要实现训练负荷，必须**先在本节写入公式、输入字段、缺失处理与展示口径**，再实现；未定义前一律不展示。

### 9.1 Garmin 厂商原生训练负荷与训练状态（只读）

**数据来源**

仅支持 Garmin MCP 提供的厂商原生训练负荷与训练状态数据，主要来源为 `get_training_load_trend`。厂商已计算的指标直接保留原始语义；本功能不适用本地计算公式，不自行计算 TRIMP、TSS、ACWR，也不复刻 Garmin 训练状态算法。

**输入字段**

训练负荷：`date`、`atl`、`ctl`、`acwr`、`acwr_status`、`acwr_percent`、`optimal_chronic_load_min`、`optimal_chronic_load_max`。

训练状态：`training_status_code`、`training_status`。

独立 `get_training_status` 接口在完成真实验证前保持 UNVERIFIED，不得与趋势接口字段混用；两套字段映射必须继续分离。

**单位**

- `atl` / `ctl`：Garmin weekly load scale，源端无独立 unit 字段，保存 `unit=null`。
- `acwr`：无量纲比值。
- `acwr_percent`：`pct`。
- `optimal_chronic_load_min` / `optimal_chronic_load_max`：Garmin weekly load scale，`unit=null`。
- 状态码：枚举值，不是测量单位。

不得将百分比与小数互换，不得擅自为 Garmin 负荷值指定 TSS 等单位。

**缺失处理**

- 无数据：`empty`。
- 部分字段缺失：`insufficient_data`，保留 `missing_fields` 和 `missing_reason`。
- 不允许缺失值填充为 0，不允许自行推算缺失指标。
- 不允许根据状态码生成未经验证的训练建议。

**展示口径**

必须展示数据日期、Garmin 原始指标、原始状态码和状态名称、数据来源、数据更新时间和缺失状态。状态名称保留厂商原始值，不擅自解释为恢复状况或训练建议。

**同步窗口与时区**

- 训练指标同步窗口固定为 28 个自然日，含首尾；`end_day` 取 `UserProfile.timezone` 的用户本地业务日期，不再使用 UTC 当天。
- 前端 Dashboard 与 Sources 页面展示统一使用 Analysis Summary 的 `as_of_local` 日期；后端缺省同步必须与其同日，只有 UTC 跨日时本地日期才可能相差一天。
- 显式 `until` 若带时区，先换算到用户时区再取日期；历史 naive `until` 保留其日期语义。时区解析复用 `analysis.resolve_user_timezone`，非法配置明确报错，不静默回退 UTC。
- 时区不是浏览器本地时区，也不是第二套独立配置；`UserProfile.timezone` 是唯一权威来源。

**功能边界**

仅支持一个 Garmin 数据源；应用侧日期查询范围最多 90 天；不支持多 Garmin 数据源合并、Recovery、Body Battery、COROS；不写入 `computed_metrics` 和 `daily_health`；不接入 Agent。

---

## 10. 数据质量管理

| 维度 | 检查项 | 呈现 |
|---|---|---|
| 完整性 | 必填缺失率、关键字段缺失（心率/轨迹/分段） | 按字段统计 + 受影响记录数 |
| 一致性 | 配速一致性、时长与分段之和偏差、单位异常 | 告警列表，可跳转到具体记录 |
| 唯一性 | 疑似重复（0.6–0.85 分）、来源键冲突 | 人工确认队列 |
| 有效性 | 越界数值、时间异常、轨迹异常；心率摘要有效范围 30–240 bpm（含边界）且各字段独立判断 | 告警 + 剔除计数；原始值保留，异常心率不参与常规统计 |
| 时效性 | 最近同步时间、增量水位、长时间未同步数据源 | 数据源页展示 |
| 溯源 | 每条记录可展开来源、原始载荷、同步/导入批次 | 详情页"数据来源"区块 |

质量报告可由 Agent 报告工具生成（`04` §6），也可在数据管理页查看（`05` §5）。质量问题的处置只做"标记/提示/重算"，**禁止静默修改用户数据**。
