# 长风赴遥 · StrideFlux（请勿下载，重大bug未及时修复）

开放式运动数据与智能分析平台  
Open Sports Data & Intelligence Platform

**源于跑者，不止于跑者。**  
**Built by runners, not only for runners.**

StrideFlux 是源于跑者需求的开源运动数据项目。它把手动导入和已连接的数据源汇集到本机，提供训练分析和可选的 AI 助手。项目以跑步为起点，骑行、游泳、徒步等运动的覆盖取决于导入数据与供应商接口。RunnerData 是内部工程名称。

## Windows 安装

从 [GitHub Releases](https://github.com/GbComG/strideflux/releases/tag/v1.5.0) 下载 StrideFlux-Setup.exe。文件未签名，Windows 可能显示未知发布者。安装后通过「长风赴遥 · StrideFlux」快捷方式启动，服务就绪时打开默认浏览器。Windows 版自带运行时，使用 127.0.0.1:8765。用户数据库位于 %LOCALAPPDATA%\RunnerData\data\runnerdata.db，故障日志位于同一数据目录的 logs 子目录。

原有安装身份与默认安装目录沿用 RunnerData 1.5.0。安装保留了旧版升级标识。负责人已在 Windows 11 虚拟机验收原始 r5 的安装、使用、卸载、重装及数据和数据源配置保留。公开构件移除了一条冻结程序内的开发机路径，并已完成打包运行回归。该重打包构件的虚拟机安装尚未重复验收。[发行说明与安装包指纹](RELEASE_NOTES.md)

## 从源码运行

需要 Windows 10/11 x64、PowerShell 7、Python 3.14.6、Node.js 24.22 和 npm。先安装依赖，再运行「启动 RunnerData.cmd」。源码模式的服务分别使用 4173 和 8001；随仓库提供的状态与停止脚本管理这两个本地服务。

~~~powershell
python -m venv backend/.venv
.\backend\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
npm ci --prefix frontend
~~~

## 记录、分析和数据源

- 在「数据」预览并导入支持的训练文件，然后在活动、概览和分析页查看本地结果。训练负荷、心率、睡眠与恢复指标随设备及数据覆盖而变化。
- Garmin 使用独立 Sidecar 或已配置的本机 MCP 服务。上游服务为 [Taxuspt/garmin_mcp](https://github.com/Taxuspt/garmin_mcp) 社区项目。实机登录和运动数据同步需用户授权。
- COROS 使用官方远程 MCP 及浏览器 OAuth，授权存储由本机策略保护。设备连接和真实同步尚需对应授权与验收。
- 在「设置」配置兼容 OpenAI API 的模型服务后，可用 Agent 查询已导入的训练数据。会话内容与部分工具证据可能发送给选择的模型服务。模型可跳过，浏览训练和统计仍可使用。

数据目录在安装目录之外。正式训练文件、数据库、密钥和原始供应商响应应保留在本机。Windows 桌面版使用 DPAPI 保护本机根密钥。真实厂商登录、OAuth、真实数据链路和完整原生 DPAPI 场景仍待独立验收。应用日志保留错误事件与堆栈位置，用户凭据不应复制到日志或问题报告。

## 架构与测试

React、TypeScript 和 Vite 构建浏览器界面。FastAPI 承载本机 API，SQLAlchemy 与 Alembic 管理 SQLite。供应商适配器将授权数据映射为统一字段。Agent 使用受控工具访问本地训练数据。详见[架构](ARCHITECTURE.md)、[OpenAPI](docs/contracts/openapi.yaml)与[公开测试](docs/PUBLIC_TESTING.md)。

## 参与开发

在独立分支上修改代码，并用合成数据复现问题。测试步骤见[公开测试说明](docs/PUBLIC_TESTING.md)。提交 issue 时请附版本、复现步骤和已脱敏的日志。请保留上游版权声明与许可证，并在相关改动中说明数据来源、适用条件和测试范围。

## Acknowledgments

特别感谢 **Alexandre Domingues** 与 [Taxuspt/garmin_mcp](https://github.com/Taxuspt/garmin_mcp) 的贡献者。他们提供了 MIT 许可的 Garmin Connect MCP 服务和登录工具，Windows 候选包复用对应的固定版本。StrideFlux 的本地适配、数据契约、进程管理和原生界面由项目自行实现。

感谢 FastAPI、SQLAlchemy、Alembic、React、ECharts、Python、PyInstaller 和 Inno Setup 的维护者。各项目的具体贡献与官方来源见[完整致谢](ACKNOWLEDGMENTS.md)。

## Third-party Licenses

项目源码按 [MIT License](LICENSE) 发布，版权为 2026 GbComG。第三方组件沿用原许可证。固定版本、使用方式、版权声明、分发位置与保留义务见 [Third-party Notices](THIRD_PARTY_NOTICES.md)。作者致谢与许可证义务分别记录。

