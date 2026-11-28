# 公开测试

GitHub Actions 在 Windows 上运行公开主套件、SQLite 迁移套件与本机 HTTP 启动检查，以及前端测试、TypeScript 类型检查和生产构建。工作流只用临时数据库与合成环境数据。后端首次安装依赖使用 backend/requirements.txt，前端使用 package-lock.json。

公开主套件由 backend/pytest.ini 中的 marker 选择规则定义。原有用例按运行前提分层：

| 场景 | 公开 CI | 授权测试环境 |
| --- | --- | --- |
| 单元、API 契约、合成数据与 SQLite | 运行 | 可重复运行 |
| 供应商工具 schema 守卫 | 使用自编合成描述符和固定测试摘要，保留原断言 | 用 RUNNERDATA_PRIVATE_COROS_SCHEMA 指定已获准使用的档案，测试原合同摘要 |
| 私有 Garmin/COROS 回放 | private_replay 用例不选入 | 在合适的私有测试副本和获准的样本目录运行 pytest -m private_replay |
| Windows 原生凭据保护 | windows_dpapi 用例不选入 | 在独立 Windows 配置中以合成数据运行 pytest -m windows_dpapi |
| 真实设备、厂商授权、模型外部服务 | 在单元/API 测试中使用合成数据或替身 | 由获准的独立集成流程验收 |

后端公开用例无需外部设备、账号或支付服务。测试通过说明公开分层范围内的行为已通过。安装器、厂商真实设备和原生凭据保护有各自的验收记录。
