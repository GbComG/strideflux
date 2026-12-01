from time import perf_counter

entry_started = perf_counter()

import sys

if "--mcp-server" in sys.argv[1:]:
    # 冻结包内没有独立的 python.exe：Agent 的内部 MCP Server 必须由同一个 exe
    # 以无窗口模式启动，否则 DSH 会反复报 "strideflux 连接失败"。
    from app.mcp.strideflux_server import main as mcp_main

    raise SystemExit(mcp_main())

from app.desktop import main

if __name__ == "__main__":
    raise SystemExit(main(entry_started))
