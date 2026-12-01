# StrideFlux v1.5.1

**Bug-fix and hardening release**  
**Built by runners, not only for runners.**

1.5.1 修复了 1.5.0 遗留的同步与打包问题，并把 COROS 历史数据、FIT 运动流接入、Agent 审批链路补齐到可日常使用的状态。
安装包与校验值见本页底部；完整变更见 [CHANGELOG](CHANGELOG.md)。

## 本次修复的重点

| 领域 | 1.5.0 | 1.5.1 |
|---|---|---|
| COROS 增量同步 | 水位可能被补历史拉回，导致反复重跑整段窗口 | 水位取所有完整窗口右端的最大值；重复同步保持幂等 |
| 摘要 / 详情 / 圈次 | 详情失败会连累摘要水位 | 三者解耦，各自独立检查点与恢复 |
| 未收录运动码 | 整条记录被拒绝且不记录码值 | 补齐实测映射，并在拒绝事件里带上观测值 |
| FIT 运动流 | 只识别"有配额" | 识别厂商每日 50 文件限额，命中停批写冷却；新增断点续跑运维入口 |
| Agent 审批 | 运行时缺少审批桥，越界写必然失败 | 运行时升级到 0.2.2rc2，逐次审批可用 |
| 打包 | `APP_ENV` 仍为 dev，`/openapi.json` 可读 | 显式 prod，桌面模式关闭文档路由 |

## 已知限制

- FIT 下载受厂商每日配额限制，需分批补全；**不保证所有历史活动都有完整运动流**。
- 部分厂商详情/圈次因原始数据缺失无法补齐（标记为不支持，不补 0、不猜测）。
- Agent 完全授权模式尚未发布，仅提供只读与工作区写入两种模式。
- 安装包未做代码签名，Windows 可能提示未知发布者。

## Windows 安装

从下方 Assets 下载 `StrideFlux-1.5.1-Setup.exe` 与 `StrideFlux-1.5.1-Setup.exe.sha256`，
校验后按提示安装（按用户安装，无需管理员）。安装器不会关闭你正在运行的实例，也不会在安装完成后自动启动应用。
卸载不会删除 `%LOCALAPPDATA%\RunnerData` 下的用户数据。

---

# StrideFlux v1.5.0 — Initial Public Release

**Public Preview for vendor integrations**  
**Built by runners, not only for runners.**

长风赴遥 · StrideFlux 是开放式运动数据与智能分析平台。此版本首次公开源代码和 Windows 安装器。你可以导入自己的训练文件，在本机查看活动和统计，也可以配置模型使用可选的 AI 训练助手。

## Windows 安装

在 GitHub Release 的 Assets 中下载 StrideFlux-Setup.exe。安装器包含运行时。打开「长风赴遥 · StrideFlux」后，启动窗会显示对应阶段，服务就绪后打开默认浏览器。

| 项目 | 值 |
|---|---|
| 产品版本 | 1.5.0 |
| 文件 | StrideFlux-Setup.exe |
| 大小 | 75,422,179 字节 |
| SHA-256 | d64dc58e879f10105d10a06cea681e161fc4ba8a1a1d2628ef608ee852509dad |
| Windows Authenticode | 未签名，Windows 可能显示未知发布者 |

负责人已在 Windows 11 虚拟机验收原始 r5 的安装、使用、卸载、重装及数据和数据源配置保留。此公开构件移除了冻结程序内的一条开发机路径，产品逻辑保持一致。重新构建的安装包已通过宿主机打包运行回归，尚未对这个新哈希重复虚拟机安装。SQLite 文件位于 %LOCALAPPDATA%\RunnerData\data\runnerdata.db，本地日志位于 %LOCALAPPDATA%\RunnerData\logs。

## 预览范围

- Garmin 与 COROS 连接取决于账号、地区、设备、厂商服务和授权。安装器随附固定版社区 Garmin MCP。COROS 使用官方远程接口。
- 真实 Garmin 登录、COROS OAuth、设备数据同步及完整的原生 Windows DPAPI 场景仍待分别验收。公开 CI 使用合成数据。
- Agent 需要用户自行配置模型服务。它通过受控工具查询已导入的数据。实际覆盖取决于记录质量、当前模型与已配置数据源。

[源码与安装说明](README.md) · [MIT](LICENSE) · [致谢](ACKNOWLEDGMENTS.md) · [第三方许可证](THIRD_PARTY_NOTICES.md) · [SBOM](SBOM.spdx.json)

