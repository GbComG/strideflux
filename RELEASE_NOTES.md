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

