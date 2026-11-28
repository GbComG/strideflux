# Third-party Notices

长风赴遥 · StrideFlux 的项目代码按 [MIT](LICENSE) 发布，版权为 2026 GbComG。以下项目由原权利人按各自条款提供。感谢与致谢见 [ACKNOWLEDGMENTS.md](ACKNOWLEDGMENTS.md)。

## Garmin MCP

| 项 | 发行记录 |
|---|---|
| 上游项目 | [Taxuspt/garmin_mcp](https://github.com/Taxuspt/garmin_mcp) |
| 版权人 | Alexandre Domingues，依据固定版 LICENSE |
| 上游版本 | 0.1.0（固定提交的 pyproject.toml） |
| 固定来源 | [a2ca5fcac34524b83814fe2fcf3d479f8a75983f](https://github.com/Taxuspt/garmin_mcp/tree/a2ca5fcac34524b83814fe2fcf3d479f8a75983f) |
| 许可证 | [MIT 原文](https://raw.githubusercontent.com/Taxuspt/garmin_mcp/a2ca5fcac34524b83814fe2fcf3d479f8a75983f/LICENSE)，版权行 Copyright (c) 2025 Alexandre Domingues |
| 直接使用 | 既有冻结 Sidecar 中的 garmin-mcp.exe 和 garmin-mcp-auth.exe 分别执行上游服务与登录 CLI，二进制归档包含上游 garmin_mcp 包。复用原有冻结 bundle。服务和认证 EXE 中的上游模块均与固定源码重新编译的代码对象匹配，安装包版本和上游来源见本文件与 SPDX SBOM。此比较涵盖运行字节码与常量，忽略编译路径和位置表。 |
| 项目自写部分 | backend/app/adapters/garmin*.py 的工具契约、适配和字段映射，backend/app/services/garmin_sidecar.py 的包验证、进程管理，API 控制和前端数据源卡片，及本轮的 ConPTY 桥接和原生对话框。 |
| 分发文件 | 安装布局的 _internal/garmin-sidecar/ 内随附上游 LICENSE、sidecar-manifest.json、THIRD_PARTY_NOTICES.txt 与 licenses/。两个 EXE 各自带其冻结的 Python 运行时。 |
| 保留义务 | MIT 要求在软件全部副本或实质部分中保留该版权声明和许可声明。项目保留上游完整 LICENSE。服务归档 23 个模块、认证归档 24 个模块已比对，主应用冻结归档中没有 garmin_mcp 模块。 |
| 品牌关系 | Garmin MCP 是社区项目。Garmin Connect 属于外部服务，第三方标识保留其原有归属。 |

## 核心组件及用途

| 组件 | 维护来源 | 实际使用 | 声明 |
|---|---|---|---|
| FastAPI 0.165.0／Starlette | [FastAPI](https://github.com/fastapi/fastapi)／[Starlette](https://github.com/Kludex/starlette) | 直接后端框架／底层 ASGI | MIT／BSD-3-Clause |
| SQLAlchemy 2.1.9、Alembic 1.20.1 | [SQLAlchemy 作者与贡献者](https://github.com/sqlalchemy) | 数据库访问与迁移，依赖库 | MIT |
| Pydantic 2.14.4 | [Pydantic](https://github.com/pydantic/pydantic) | 数据模型校验，依赖库 | MIT |
| HTTPX 0.29.0 | [Encode HTTPX 贡献者](https://github.com/encode/httpx) | 回环、服务与第三方 HTTP 请求 | BSD-3-Clause |
| Uvicorn | [Uvicorn 贡献者](https://github.com/Kludex/uvicorn) | 本地 ASGI 服务 | BSD-3-Clause |
| React 19.3.1、React Router 7.18.5 | [React](https://github.com/facebook/react)／[React Router](https://github.com/remix-run/react-router) | 被前端生产构建包含的界面依赖 | MIT |
| Apache ECharts、zrender | [Apache ECharts](https://echarts.apache.org/)／[zrender](https://github.com/ecomfe/zrender) | 图表组件 | Apache-2.0／BSD-3-Clause；保留实际原文和 NOTICE |
| Leaflet | [Leaflet 贡献者](https://github.com/Leaflet/Leaflet) | 地图组件 | BSD-2-Clause |
| Vite、Tailwind CSS | [Vite](https://github.com/vitejs/vite)／[Tailwind CSS](https://github.com/tailwindlabs/tailwindcss) | 前端构建与样式，工具本身不作为 Node.js 安装运行时；构建输出由 Vite 清单记录 | MIT |
| CPython 3.14.6、Tcl/Tk、SQLite | [Python Software Foundation](https://www.python.org/psf/)／[Tcl/Tk](https://www.tcl.tk/)／[SQLite Authors](https://www.sqlite.org/copyright.html) | 安装包内置运行时和数据库引擎 | PSF 及历史声明／Tcl/Tk 许可／public domain |
| PyInstaller 6.21.0 | [PyInstaller 贡献者](https://github.com/pyinstaller/pyinstaller) | 冻结工具和进程 bootloader | GPL-2.0-or-later with bootloader exception；部分文件 Apache-2.0，见 [固定版本 COPYING](https://github.com/pyinstaller/pyinstaller/blob/v6.21.0/COPYING.txt) |
| Inno Setup 7.1.1 | [Jordan Russell、Martijn Laan 及贡献者](https://github.com/jrsoftware/issrc) | 安装器生成工具与安装引擎 | 见编译器随附许可原文 |
| MCP 协议 | [Model Context Protocol](https://modelcontextprotocol.io/) | StrideFlux 主应用通过 HTTPX 实现适配器。Sidecar 的 mcp Python 包作为上游组件依赖另行计入。 | 规范参考与依赖两项分开记录 |
| COROS | [COROS](https://www.coros.com/) | 外部远程服务与 OAuth/MCP 提供方，项目编写自己的适配器 | 不打包 COROS 服务器源码 |
| Windows ConPTY | [Microsoft Windows 文档](https://learn.microsoft.com/en-us/windows/console/creating-a-pseudoconsole-session) | 按 Windows API 文档独立实现桥接 | 随 Windows 提供的接口 |

安装产物法律目录为 _internal/legal。Python 包版权文本、原生运行时许可证、Sidecar 许可证和 Vite 生成前端许可证清单按分发位置保留。逐件组件含实际版本和归属证据，见 [SPDX SBOM](SBOM.spdx.json)。构建工具与运行时组件分别标记。


## 附加分发条款

certifi 2026.11.20 按 MPL-2.0 分发。由该版本安装来源提取的 certifi 源码形式（含 CA 数据文件）位于 THIRD_PARTY_LICENSES/certifi/source/certifi，许可证位于同一组件的发行元数据目录。上游版本也可从 [PyPI](https://pypi.org/project/certifi/2026.11.20/) 获取。许可证覆盖义务针对该组件的文件。

PyInstaller 冻结构件按固定版本的 bootloader 例外处理，第三方依赖条款继续适用。安装器保留 Inno Setup 原有声明，项目附带其许可证原文。第三方架构、授权服务与产品不构成赞助关系。

旧 Sidecar 第三方工具清单包含 pygame-ce（LGPL）。三份运行归档未发现 pygame 模块；旧清单的这一项属于构建环境库存，分发以实际构件为准。复制于 CPython 的原生运行库和版本来源逐一列在构件侧的 SBOM 中。
