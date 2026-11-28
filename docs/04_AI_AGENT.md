# 04 · AI_AGENT — AI Agent 技术规范

**定位**：RunnerData 的核心特色模块。定义 Agent 的职责边界、模型接入、工具系统、执行流程、权限与真实性约束。
**一句话约束**：**Agent 必须具备真实的后端工具调用能力；模型负责理解与表达，数据只由后端工具产出。**

---

## 1. Agent 定位

Agent 是"能查库、能计算、能画图、能出报告"的分析助手，不是聊天客服。

- 用户以自然语言提出运动数据问题 → Agent 判断数据需求 → 调用后端工具 → 获得结构化结果 → 组织文字分析 → 前端展示文字/表格/图表。
- 禁止：只接一个大模型 API + 聊天页面；模型"声称"查询了数据；把用户引导到别的页面自己看。
- 默认能力是**只读分析**；任何影响用户数据的写操作必须显式授权（§9）。

---

## 2. 大模型 API 接入

| 项 | 规范 |
|---|---|
| 接口形态 | OpenAI 兼容的 Chat Completions + Tool Calling（或等价能力）；具体供应商待定⚠待验证 |
| 配置项 | `base_url`、`api_key`、`model`、`temperature`、`max_tokens`、`timeout` |
| 存储 | 存 `settings` 表；`api_key` 加密存储，接口只返回是否已配置与掩码 |
| 校验 | 保存前执行一次最小连通性测试（一次极短 completion），失败不落库 |
| 不得暴露 | API Key 不得返回前端、不得写入 Git、不得写入日志 |
| 能力兜底 | 若所选模型不支持工具调用，Agent 功能不可上线，必须换模型而不是伪造工具调用 |

模型参数可通过系统设置页配置（`05` §8），普通用户不需要改代码。

---

## 3. 工具注册机制

```python
@tool(
    name="activities_query",
    description="查询训练记录：列表/详情/分段/采样曲线，按时间与类型、距离、配速、心率筛选",
    params_schema=ActivitiesQuerySchema,   # view + 过滤条件，见 §5.1
    scopes={"read"},
    timeout_s=15,
    max_result_items=100,
)
def activities_query(user_ctx: UserCtx, params: ActivitiesQueryParams) -> ToolResult:
    ...
```

注册表职责：

| 职责 | 说明 |
|---|---|
| 声明 | 名称、自然语言描述（给模型看）、参数 JSON Schema、返回结构、权限域（read / sync / write）、超时、最大返回条数 |
| 暴露 | `list_tools()` 生成模型可用的 tool 定义；**只暴露当前用户权限允许的工具** |
| 执行 | 参数校验 → 权限校验 → 注入 `user_ctx`（模型不能指定他人身份）→ 执行 → 结果截断/脱敏 → 审计 |
| 审计 | 写 `agent_tool_calls`：工具名、参数摘要、结果摘要（含记录 ID）、耗时、状态、错误码 |
| 错误 | 统一返回 `{ok:false, code, message, hint}`，由模型向用户解释，不抛裸异常 |

硬性规则：

- 工具必须是**后端真实可执行的函数/服务**，不得是返回固定 JSON 的桩。
- 工具的入参校验在服务端完成；模型传来的非法参数直接拒绝并回传错误说明。
- 工具返回必须携带 `data_range`（时间范围）、`sample_size`（记录数）、`is_simulated_included`（是否含模拟数据）三个元字段，供模型在回答中如实说明。

---

## 4. 工具设计原则与总览〔D-17〕

**原则：少而稳。** 模型侧只暴露 **7 个粗粒度工具**，每个工具用 `view` / `metric` / `op` / `chart_type` 等枚举向内分发；原子能力一个不减（全覆盖映射见 §6）。原因：工具数量超过 20 后，模型选错率、参数幻觉和上下文开销都会明显上升。

| # | 工具 | 覆盖域 | 关键枚举 |
|---|---|---|---|
| 1 | `activities_query` | 训练记录查询 | `view`: list / detail / laps / stream |
| 2 | `stats_compute` | 统计与趋势 | `metric`: summary / volume / compare / type_distribution / pace_trend / hr_trend / hr_zones / hr_pace_relation / structure / personal_best |
| 3 | `data_process` | 数据处理与质量 | `op`: filter / aggregate / quality / compare_activities / build_payload |
| 4 | `chart_build` | 图表 | `chart_type`: volume_line / pace_line / hr_line / type_pie / activity_curve / range_compare / hr_zone_bar / pace_distribution / calendar_heatmap / hr_pace_scatter |
| 5 | `report_generate` | 报告 | `report_type`: training_summary / period_analysis / activity_compare / data_quality |
| 6 | `sync_manage` | 数据源与同步〔补〕 | `op`: status / trigger / job |
| 7 | `profile_get` | 生理基线〔D-18〕 | 读取 `hr_max`/`hr_rest`/区间模型/单位偏好 |

---

## 5. 七个工具定义

> 所有工具统一返回 `{ok, data, error, meta}`；`meta` 必含 `data_range`、`sample_size`、`metric_definitions`、`includes_simulated`。

### 5.1 `activities_query`

| 参数 | 说明 |
|---|---|
| `view` | `list`（默认）/ `detail` / `laps` / `stream` |
| `start`, `end` | 时间范围（UTC 或带时区） |
| `activity_id` | `detail` / `laps` / `stream` 必填 |
| `limit` | 默认 20，上限 100；触顶返回 `truncated: true` |
| `activity_type` | 类型筛选 |
| `distance_min/max`, `pace_min/max`（秒/km）, `hr_min/max` | 数值筛选 |
| `q` | 标题/备注关键字 |
| `stream_type`, `max_points` | `stream` 时使用，默认 ≤500 点 |
| `sort` | `date_desc`（默认）/ `date_asc` / `distance_desc` / `pace_asc` |

行为：`list` 只返回精简列表（不含曲线与原始载荷）；`detail` 返回摘要、来源、可用字段与缺失字段；`laps` 返回分段表；`stream` 返回抽稀序列。

### 5.2 `stats_compute`

| `metric` | 输出 | 备注 |
|---|---|---|
| `summary` | 总跑量、次数、总时长、平均配速、平均心率 | 口径引用 `02` §9 |
| `volume` | 日/周/月/年序列 | `group_by`: day / week / month / year |
| `compare` | 两区间对比：差值、变化率 | 需 `compare_ranges` |
| `type_distribution` | 类型 × 次数/距离 | 双口径 |
| `pace_trend` | 配速序列（可含趋势线） | 返回聚合粒度 |
| `hr_trend` | 平均/最大心率序列 | 缺失记录排除并回报 |
| `hr_zones` | Z1–Z5 时长与占比 | **需 `user_profiles` 基线**；缺失返回 `409` 与原因〔D-18〕 |
| `hr_pace_relation` | 散点（配速 × 心率） | 不下因果结论 |
| `structure` | 训练结构占比 | 类型以来源/设置为准 |
| `personal_best` | 最长距离、标准距离最快用时 | 依赖分段/采样；不足时返回"数据不足" |

### 5.3 `data_process`

| `op` | 说明 |
|---|---|
| `filter` | 在已取结果上二次筛选（类型/距离/配速/心率/日期） |
| `aggregate` | 按维度聚合（周/月/类型/配速区间/心率区间） |
| `quality` | 缺失值、异常值、疑似重复检查 |
| `compare_activities` | 2–5 次指定训练对比（距离、时长、配速、心率、分段） |
| `build_payload` | 产出结构化分析载荷（供模型组织文字或图表消费） |

### 5.4 `chart_build`

返回 `echarts_option` + `series` + `meta`（单位、时间范围、是否含模拟数据）。模型**只可引用，不可改数**。

| `chart_type` | 用途 |
|---|---|
| `volume_line` | 跑量趋势折线 |
| `pace_line` | 配速变化折线（Y 轴反转） |
| `hr_line` | 心率变化折线 |
| `type_pie` | 训练类型分布环图 |
| `activity_curve` | 单次训练曲线（配速/心率/海拔叠加） |
| `range_compare` | 时间段对比 |
| `hr_zone_bar` | 心率区间堆叠条（Garmin Connect / COROS 同款呈现）〔D-18〕 |
| `pace_distribution` | 配速分布直方 |
| `calendar_heatmap` | 训练日历热力 |
| `hr_pace_scatter` | 心率—配速散点 |

### 5.5 `report_generate`

| `report_type` | 输出 |
|---|---|
| `training_summary` | 统计报告（Markdown + 图表配置） |
| `period_analysis` | 周期分析报告（周/月/训练周期） |
| `activity_compare` | 训练对比报告 |
| `data_quality` | 数据质量报告 |

报告头固定写：数据范围、样本量、口径（引用 `02` §9）、是否含模拟数据。

### 5.6 `sync_manage`〔补〕

| `op` | 说明 | 权限 |
|---|---|---|
| `status` | 数据源状态、最近同步结果 | read |
| `trigger` | 触发同步（内部调 `SyncService`，参数同 `03` §7.1） | sync |
| `job` | 查询任务状态与统计 | read |

`trigger` 硬约束：用户本轮**明确要求**或授权策略允许；执行前回传"数据源 + 时间范围"等待确认；不得静默触发（见 §9.2）。

### 5.7 `profile_get`〔D-18〕

返回 `hr_max`、`hr_rest`、`hr_zone_model`、区间边界、单位偏好。用于：回答前判断心率类问题是否可算；不可算时如实说明"需先完善生理基线"。

---

## 6. 能力映射（原文 30 项全覆盖）

| 原文能力 | 落到工具 · 枚举 |
|---|---|
| 按时间范围查询 / 最近 N 次 / 类型·距离·配速·心率筛选 | `activities_query` · `view=list` |
| 查询指定训练详情 | `activities_query` · `view=detail` |
| 查询训练分段 | `activities_query` · `view=laps` |
| 查询可用数据字段 | `activities_query` · `view=detail`（`available_fields`/`missing_fields`） |
| 统计总跑量 / 次数 / 总时长 / 平均配速 / 周跑量 / 月跑量 | `stats_compute` · `summary` / `volume` |
| 比较不同时间段 | `stats_compute` · `compare` |
| 统计不同训练类型 | `stats_compute` · `type_distribution` |
| 分析配速趋势 / 心率趋势 | `stats_compute` · `pace_trend` / `hr_trend` |
| 心率区间与强度分布 | `stats_compute` · `hr_zones` |
| 数据筛选 / 聚合 / 缺失值 / 异常值 / 训练对比 / 结构化结果 | `data_process` · `filter`/`aggregate`/`quality`/`compare_activities`/`build_payload` |
| 跑量趋势图 / 配速图 / 心率图 / 类型分布 / 单次曲线 / 时间段对比 | `chart_build` · 对应 `chart_type` |
| 统计报告 / 周期报告 / 对比报告 / 质量报告 | `report_generate` · 对应 `report_type` |
| 数据源状态 / 触发同步 / 任务查询 | `sync_manage` · `status`/`trigger`/`job` |

> 合并只改变"模型看到几个工具"，不改变任何能力实现；每个枚举分支必须独立实现、独立测试（`06` A-01～A-12 覆盖）。

---

## 7. 多步骤工具调用与执行流程

### 7.1 流程（与原始要求一致）

```
用户提问
 → 意图理解（需要什么数据、什么时间范围、什么口径）
 → 选择工具并构造参数
 → 后端执行：权限校验 → 数据查询 → 计算
 → 返回结构化结果（含 data_range / sample_size / 模拟标识）
 → 模型组织文字分析（引用真实数值）
 → 前端渲染文字、表格、内嵌图表
```

### 7.2 多步骤控制

| 机制 | 默认值 |
|---|---|
| 最大工具调用轮次（steps） | 8 |
| 单轮最大工具调用数 | 4 |
| 总执行时限 | 60 s（超时返回已完成部分 + 说明） |
| 相同工具相同参数重复调用 | 命中缓存，不重复查询 |
| 连续失败 | 3 次同一工具失败即停止并说明 |
| 无进展检测 | 连续 2 轮无新数据则收敛作答 |

复杂问题（如"找出跑量变化最明显的阶段并解释"）允许链式：`stats_compute(volume)` → `stats_compute(compare)` → `chart_build(volume_line)` → 组织回答。模型只需在同一工具内切换枚举，选择面更小。

---

## 8. Agent 与 MCP 的关系

必须区分两种能力：

| 能力 | 归属 | 作用 |
|---|---|---|
| 数据源 MCP 接入 | 适配器层 | 从 COROS / Garmin 获取数据 |
| Agent 工具调用 | 服务层 / 工具层 | 查询与分析 RunnerData 内部数据 |

- Agent **不得**绕过统一数据服务直接操作外部平台。
- 正确数据流：`外部 MCP → 适配器 → 标准化 → RunnerData 数据库 → 查询与分析工具 → Agent → 前端`。
- 外部 MCP 工具**默认不暴露**给模型。若未来需要，必须显式注册、限定工具范围、逐次权限检查，禁止把全部外部工具无条件开放。

---

## 9. 数据真实性与权限控制

### 9.1 真实性（硬约束）

1. 所有结论必须有实际查询/计算结果支撑。
2. 不编造训练记录、跑量、配速、心率等任何数字。
3. 查询不到数据时明确说明"暂无数据"，并给出可能原因（未导入/未同步/时间范围无记录）。
4. 数据不足时说明分析局限（样本量、字段缺失、时间跨度）。
5. 回答中说明**使用的时间范围**与**关键指标口径**。
6. 重要结论可追溯到具体 `activity_id`（工具结果中携带）。
7. 模拟数据必须显式标识，不与真实数据混算后不区分呈现。
8. Agent 应能识别并区分：用户真实数据 / 模拟数据 / 尚未导入的数据 / 数据源同步失败 / 缺少关键字段的数据。

### 9.2 权限

- 初期**只读为主**。未经用户确认，Agent 不得：删除训练记录、修改训练记录、删除数据源、修改 MCP 配置、修改用户设置、执行任何影响用户数据的操作。
- `sync_manage(trigger)` 属 sync 权限域：需用户明确请求或授权策略允许 + 执行前确认（展示数据源与范围）。同步不删除数据，但仍须留痕。
- 未来增加写能力时：执行前展示具体操作（对象、字段、影响条数）并获得明确确认，确认结果写入审计。
- 模型**不得**获得数据库连接凭证，不得绕过后端权限系统。

---

## 10. 对话历史

| 项 | 规范 |
|---|---|
| 存储 | `agent_conversations` / `agent_messages`；消息含 role、content、结构化载荷（表格/图表）、工具调用引用 |
| 归属 | 按 `user_id` 隔离；会话不可跨用户访问 |
| 上下文携带 | 默认最近 6 轮完整消息 + 更早内容的摘要；摘要由后端生成并标注"摘要" |
| 清空 | 支持删除单会话；删除不影响训练数据 |
| 可追溯 | 每条回答关联其使用的工具调用记录，可在 UI 展开"分析依据"（数据范围、记录数、口径） |

---

## 11. Token 优化（运行时）

- 不把全部历史记录放入上下文；先查询筛选，只回传当前问题需要的结构化结果。
- 大规模统计交给 SQL / Pandas，模型只看聚合与摘要。
- 列表类结果默认限额（如 20 条）+ 摘要统计；需要更多时再分页查询。
- 相同查询命中缓存；同一轮内避免重复调用。
- 图表使用结构化数据生成，模型不生成数值。
- 设置工具调用次数上限与总时限，避免无限重试与死循环。
- 长会话使用摘要压缩，而非全量重投。

---

## 12. 示例问答（验收参考场景）

| 用户问题 | 期望工具链 | 期望输出 |
|---|---|---|
| 分析我最近一个月的跑步训练情况 | `activities_query(list)` → `stats_compute(summary)` → `chart_build(volume_line)` | 文字分析 + 指标卡 + 折线图，注明范围与口径 |
| 对比最近两个月的跑量变化 | `stats_compute(compare)` → `chart_build(range_compare)` | 对比表 + 变化率 + 图 |
| 找出最近训练中距离最长的五次跑步 | `activities_query(list, sort=distance_desc, limit=5)` | 列表 + 简要解读 |
| 对比两次指定训练的表现 | `data_process(compare_activities)` → `chart_build(activity_curve)` | 对比表 + 曲线 |
| 统计本周不同训练类型的次数 | `stats_compute(type_distribution, range=本周)` → `chart_build(type_pie)` | 计数表 + 饼图 |
| 根据历史数据生成训练数据报告 | `report_generate(period_analysis)` | Markdown 报告 + 图表 |
| 帮我同步一下 Garmin 最近一周的数据 | `sync_manage(status)` → `sync_manage(trigger)`（确认后执行） | 同步任务摘要 + 结果 |
| 我最近心率区间分布如何（但未配置基线） | `profile_get` → 基线缺失 → 说明需先完善生理基线 | 不编造，给出补齐建议 |

---

## 13. 验收口径（对应 Phase 4）

- 至少一个**真实**闭环：用户提问 → 工具查库 → 后端计算 → 模型组织 → 对话内展示图表。
- 至少一个 Agent 触发同步的端到端流程（含确认、执行、结果回传）。
- 数值可核验：回答中的关键数字能在对应工具结果中找到。
- 无数据时不编造；模拟数据有标识。
- 越权操作被拒绝并给出可读提示。
