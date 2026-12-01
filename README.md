# 长风赴遥 · StrideFlux

**本地优先的个人跑步训练数据平台** · 多数据源统一接入 · 确定性训练分析 · AI Agent 辅助决策

Local-first personal running training data platform — unify Garmin / COROS / manual imports,
compute training metrics deterministically, and let an AI agent explain them with cited tool output.

**源于跑者，不止于跑者 · Built by runners, not only for runners.**

[![Release](https://img.shields.io/github/v/release/GbComG/strideflux?label=release)](https://github.com/GbComG/strideflux/releases)
[![License](https://img.shields.io/github/license/GbComG/strideflux)](LICENSE)
![Platform](https://img.shields.io/badge/platform-Windows%20x64-0078D4)
![Python](https://img.shields.io/badge/python-3.14-3776AB)
![React](https://img.shields.io/badge/react-19-61DAFB)

---

## 他能做什么

StrideFlux 把散落在不同平台上的跑步记录收回到**你自己的电脑**上：统一成一套活动模型，
用确定性代码算出统计与分段，再让 AI Agent 在这些真实数字上做解释和复盘。
它**不是**云 SaaS，**不是**社交跑步平台，也不会上传你的训练记录。

适合这样的用户：同时使用 Garmin 和 COROS（或还有手工记录）、希望数据留在本机、
不想只看厂商 App 的单一指标、想让 AI 帮忙复盘但又**不接受 AI 编数字**。

> `RunnerData` 是本项目的内部工程名；对外产品名与安装包名为「长风赴遥 · StrideFlux」。

## 功能

### 数据管理

| 能力 | 说明 |
|---|---|
| Garmin 接入 | 通过本机 MCP Sidecar（上游 [Taxuspt/garmin_mcp](https://github.com/Taxuspt/garmin_mcp)，MIT）授权接入 |
| COROS 接入 | 官方远程 MCP + 浏览器 OAuth（PKCE），凭证由本机策略保护 |
| 手动导入 | 「数据」页预览并导入受支持的训练文件 |
| 统一活动模型 | 不同来源映射为同一套活动/圈次/流字段，`labelId:sportType` 等幂等键去重 |
| 活动详情与圈次 | 详情只补空缺字段、不覆盖摘要规范值；圈次保留原始单位与零距离时间型圈 |
| FIT 运动流 | 二进制 FIT 解码（签名/长度/CRC/时间跨度/距离一致性七道校验）→ 规范化 → 落库 |

### 训练分析（确定性计算，可复算）

周期统计 · 月度趋势 · 周复盘 · 周期对比 · 分距离表现区间 · 单次活动公里分段（按圈次距离加权）
· 心率/配速/步频/海拔综合 · 训练规则诊断（R9 自检）。所有数字由后端工具计算，模型只负责解释。

### AI Agent

- **DSH Runtime**（固定 `0.2.2rc2`）：多轮工具调用、事件流、审批回灌
- **27 个受控工具**：训练数据只读查询、统计计算、会话质量判定、复盘生成、计划草稿
- **结构化记忆建议**：Agent 只能"建议"，写入需要你确认
- **Markdown 报告**与工具调用时间线
- **文件操作 + 逐次审批**：见下节

### 权限与文件管理

| 模式 | 能做什么 |
|---|---|
| `read_only`（默认） | 只读本机训练数据，不能碰文件 |
| `workspace_write` | 在你授权的工作区内创建/读取/编辑/复制/移动/删除文件；越界写入触发 `approval/request`，逐次询问 |
| 完全授权 | **尚未发布**（本轮不提供） |

工作区可选、数据库与凭据目录受保护；每次越界升级都要你在界面上点一次"允许一次"。

### 桌面交付

Windows x64 安装包（Inno Setup，按用户安装，不需要管理员）· 本地 SQLite · 数据目录在安装目录之外
· 只监听 `127.0.0.1` · 卸载不删除用户数据。

## 架构

```mermaid
flowchart LR
  subgraph Client
    UI["React + TypeScript + Vite<br/>浏览器界面"]
  end
  subgraph Desktop["Windows 桌面进程 (127.0.0.1:8765)"]
    API["FastAPI<br/>/api/v1"]
    SVC["服务层<br/>同步 · 分析 · 训练资产"]
    ADP["适配层<br/>Garmin MCP · COROS MCP · 手动导入"]
    AG["Agent 编排<br/>DSH Runtime 0.2.2rc2"]
    TOOLS["工具注册表<br/>27 个受控工具"]
  end
  DB[("SQLite<br/>%LOCALAPPDATA%\RunnerData\data")]
  GMCP["Garmin Sidecar<br/>(本机 MCP)"]
  CMCP["COROS MCP<br/>(官方远程)"]
  LLM["兼容 OpenAI 的<br/>模型服务"]

  UI --> API --> SVC --> ADP
  SVC --> DB
  ADP --> GMCP
  ADP --> CMCP
  API --> AG --> TOOLS --> SVC
  AG <--> LLM
```

技术栈：React 19 + TypeScript + Vite ／ FastAPI + SQLAlchemy 2 + Alembic ／ SQLite（正式本地库，
MySQL 兼容用于开发与测试）／ MCP 适配层 ／ DSH Runtime ／ PyInstaller + Inno Setup 打包。

## 数据源与已知限制

**Garmin**：需要本机 Sidecar 或已配置的本机 MCP 服务，实机登录与同步需你本人授权。

**COROS**：支持历史摘要导入与日常增量同步。增量使用"上次完整成功水位 − 24 小时重叠窗口"，
活动摘要成功不代表详情、圈次已完整——三者是独立阶段，各自有检查点与失败记录。
详情与圈次按厂商实际返回的数据补全；厂商本身没有的字段不会用 0 或推测值填充。

**FIT 运动流**（重点）：

- 厂商**没有**逐秒流查询工具，唯一通道是下载活动 FIT 文件；
- 厂商对 FIT 下载有**每日配额**（实测会直接返回 `You have reached the daily limit of 50 activity FIT files.`）；
- 因此流补全是**独立、配额感知、可中断续跑**的批量任务：单批上限、串行请求、命中配额立即停批并写冷却时间，
  中断后从检查点继续，已入库的活动不会被重复下载；
- **不保证所有历史活动都有完整运动流**。要看覆盖率请以本机 `activity_stream` 的实际查询结果为准，
  项目不会宣称"全量流数据已就绪"。

同步失败、窗口内无数据（合法空结果）、厂商内容不兼容（无距离、运动码未收录、数值越界）三类情况
在数据库与日志里是分开记录的，不会互相掩盖。

## 安装与使用

### 系统要求（与打包配置一致）

- Windows 10 / 11 x64
- 安装包自带 Python 运行时与 Node 运行时，**无需预装** Python / Node
- 首次启动会在 `%LOCALAPPDATA%\RunnerData` 下创建数据库、日志与凭据目录

### 安装

1. 从 [Releases](https://github.com/GbComG/strideflux/releases) 下载 `StrideFlux-1.5.1-Setup.exe`
   与同名 `.sha256` 文件；
2. 校验（PowerShell）：

   ```powershell
   Get-FileHash .\StrideFlux-1.5.1-Setup.exe -Algorithm SHA256
   # 与 .sha256 文件内容逐字符比对
   ```

3. 运行安装包，按提示完成安装（按用户安装，不需要管理员权限）；
4. 从开始菜单打开「长风赴遥 · StrideFlux」，服务就绪后会打开默认浏览器。

> 安装包未做代码签名，Windows 可能提示"未知发布者"。安装器**不会**关闭你正在运行的实例，
> 也**不会**在安装完成后自动启动应用。

### 首次使用

1. **配置模型**（可跳过）：设置页填兼容 OpenAI API 的服务地址、模型与密钥。跳过时浏览、统计、分析仍可用，只是没有 Agent。
2. **接入数据源**：Garmin 需要本机 Sidecar 就绪；COROS 走浏览器 OAuth 授权。授权失败会明确提示是凭证过期还是网络问题。
3. **设置 Agent 权限**：默认 `read_only`；需要 Agent 写文件时切到 `workspace_write` 并选择一个工作区。
4. **备份**：开始菜单提供「备份 / 恢复 / 打开恢复副本」，备份包含数据库与校验清单。

## 隐私与安全

- **训练数据默认只在本机**：数据库位于 `%LOCALAPPDATA%\RunnerData\data`，不在安装目录内，卸载不删除。
- **凭证保护**：数据源凭证以 AES-GCM 加密存储，本机根密钥由 Windows DPAPI 保护；密钥不会出现在日志、界面或导出文件中。
- **Agent 文件权限**：默认只读；写操作需要工作区授权，越界写要逐次审批；数据库、凭据、安装目录在工作区之外。
- **网络边界**：服务只监听 `127.0.0.1`，校验 `Host` 头与请求来源，`/api/*` 需要本地会话 Cookie。
- **会离开本机的数据**：只有你在 Agent 会话里输入的内容、以及模型需要的工具结果摘要会发送给你配置的模型服务。不想这样就用 `read_only` 模式或干脆不配模型。

## 从源码运行

```powershell
python -m venv backend\.venv
.\backend\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
.\backend\.venv\Scripts\python.exe -m pip install -r backend\requirements-dsh.txt   # Agent 运行时
npm ci --prefix frontend
```

- 需要 Python 3.14.x、Node.js 24.x、PowerShell 7
- 开发模式前端 `4173`、后端 `8001`；桌面打包版统一用 `127.0.0.1:8765`
- 测试：`cd backend && .\.venv\Scripts\python.exe -m pytest tests -q`；前端 `npm test --prefix frontend`
- 详细说明见 [公开测试说明](docs/PUBLIC_TESTING.md)、[技术架构](docs/01_TECH_ARCHITECTURE.md)、[数据模型](docs/02_DATA_MODEL.md)、[数据接入与 MCP](docs/03_DATA_INGESTION_AND_MCP.md)、[AI Agent](docs/04_AI_AGENT.md)、[前端与界面](docs/05_FRONTEND_AND_UI.md)、[测试与部署](docs/06_TESTING_AND_DEPLOYMENT.md)

### 目录结构

```
backend/
  app/adapters/     # Garmin / COROS / 手动导入适配器，FIT 解码，MCP 客户端
  app/services/     # 同步、分析、Agent 编排、训练资产、备份
  app/tools/        # Agent 可调用的工具注册表
  app/api/v1/       # 本机 REST API
  alembic/          # 数据库迁移
  tests/            # 后端测试（含脱敏 fixture）
frontend/
  src/features/     # 活动、分析、Agent、设置等界面模块
packaging/windows/  # PyInstaller + Inno Setup 打包脚本
docs/               # 设计、契约与测试说明
```

## 已知限制与规划

**已交付**：多源接入、统一模型、确定性分析、Agent 多轮工具调用与逐次审批、工作区文件操作、
Windows 桌面安装包、数据库版本升级兼容。

**当前限制**：
- FIT 流受厂商每日配额限制，需分批补全；不保证历史活动全部有流数据
- 部分厂商详情/圈次因原始数据缺失无法补齐（会标记为不支持，不伪造成 0）
- Agent **完全授权模式尚未发布**，本轮只提供 `read_only` 与 `workspace_write`
- 定时同步默认关闭，需要手动开启
- 安装包未代码签名
- 仅验证 Windows x64；未支持 macOS / Linux 桌面

**规划**：定时任务可视化、更多运动类型分析、跨设备对比、完全授权模式（安全评审后再发布）。

## 版本

当前版本 **1.5.1**。变更见 [CHANGELOG](CHANGELOG.md) 与
[Releases](https://github.com/GbComG/strideflux/releases)；安装包指纹与验收摘要见 [RELEASE_NOTES](RELEASE_NOTES.md)。

## 参与开发

欢迎 issue 与 PR。请用**合成数据**复现问题（不要贴真实活动 ID、GPS 轨迹、令牌或数据库文件），
保留上游版权声明与许可证，并在改动里说明数据来源、适用条件与测试范围。
详见[公开测试说明](docs/PUBLIC_TESTING.md)。

## 致谢与许可

特别感谢 **Alexandre Domingues** 与 [Taxuspt/garmin_mcp](https://github.com/Taxuspt/garmin_mcp) 的贡献者，
他们提供了 MIT 许可的 Garmin Connect MCP 服务与登录工具。
另感谢 FastAPI、SQLAlchemy、Alembic、React、ECharts、Python、PyInstaller 与 Inno Setup 的维护者。

项目源码按 [MIT License](LICENSE) 发布，版权 2026 GbComG。第三方组件沿用原许可证，
固定版本与分发义务见[完整致谢](ACKNOWLEDGMENTS.md)与 [Third-party Notices](THIRD_PARTY_NOTICES.md)。
