"""Official COROS account regions and their OAuth/MCP origins."""

from enum import Enum


class CorosRegion(Enum):
    CN = "https://mcpcn.coros.com"
    EU = "https://mcpeu.coros.com"
    US = "https://mcpus.coros.com"

    @property
    def issuer(self) -> str:
        return self.value

    @property
    def resource(self) -> str:
        return f"{self.issuer}/mcp"


# The Windows build ships one issuer with the existing fixed loopback callback.
DEFAULT_COROS_REGION = CorosRegion.CN
