"""同步错误分类：把底层错误码翻译成"用户能区分"的类别。

任务书 §11 的要求：不能再出现"所有问题统一显示为数据源断连"。
这里做**一次性分类**，上层（API 投影、前端、Agent 工具）都读同一份判定，
避免各写一套 if。

分类刻意保持少而互斥：

| 类别 | 含义 | 典型码 |
|---|---|---|
| `connection` | 连不上（代理/端口/超时/TLS） | `COROS_PROXY_UNAVAILABLE`、`MCP_CONNECT_FAILED`、`TIMEOUT` |
| `auth` | 连上了但鉴权失败 | `UNAUTHORIZED`、`TOKEN_*`、`OAUTH_*` |
| `shape` | 连上了、也鉴权了，但**返回内容不符合契约** | `GATE_*`、`T10_GATE_*`、`SCHEMA_*`、`*_NOT_JSON` |
| `partial` | 数据只拿到一部分（截断/详情失败/指标失败） | `RESULT_TRUNCATED`、`ACTIVITY_ENRICHMENT_PARTIAL`、`TRAINING_METRICS_PARTIAL` |
| `empty` | 请求成功但确实没有数据 | `NO_RECORDS_PERSISTED` |
| `internal` | 其它（含本地配置/装配问题） | `ADAPTER_NOT_CONFIGURED`、`DATA_SOURCE_AMBIGUITY` |

**shape 与 connection 必须分开**：`GATE_HEADER_INVALID` 说明请求已经打到厂商并拿回了内容，
只是内容不合格——把它报成"断连"会让人一直去查网络。

这个模块是纯函数，不碰数据库、不发请求。
"""

from __future__ import annotations

from dataclasses import dataclass

CONNECTION = "connection"
AUTH = "auth"
SHAPE = "shape"
PARTIAL = "partial"
EMPTY = "empty"
INTERNAL = "internal"

_LABELS = {
    CONNECTION: "数据源连接失败（网络/代理/端口）",
    AUTH: "数据源鉴权失败（登录或令牌失效）",
    SHAPE: "厂商返回内容不符合契约（已连上，但不是预期数据）",
    PARTIAL: "数据只同步了一部分",
    EMPTY: "请求成功，但没有新数据",
    INTERNAL: "本地配置或内部错误",
}

#: 前缀规则：命中即归类（顺序有意义，先具体后笼统）。
#: 关键字规则：**包含即命中**（错误码经常是 `REQUEST_TIMEOUT` 这种前缀不固定的形状）。
#: 顺序有意义：shape 最先判（否则 `GATE_NOT_JSON` 会被 "JSON" 之后的规则抢走），
#: 其次 partial（`ACTIVITY_ENRICHMENT_PARTIAL` 含 PARTIAL），再连接、鉴权、空数据。
_KEYWORD_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("GATE_", "SCHEMA_", "SHAPE_", "NOT_JSON", "NOT_OBJECT", "HEADER_INVALID",
      "RESPONSE_SHAPE", "STRUCTURED_", "JSON_"), SHAPE),
    (("TRUNCATED", "PARTIAL", "ENRICHMENT", "DETAIL_"), PARTIAL),
    (("PROXY_", "CONNECT", "TIMEOUT", "TLS", "NETWORK", "HTTP_5", "UNREACHABLE"), CONNECTION),
    (("AUTH", "TOKEN", "OAUTH", "UNAUTHORIZED", "FORBIDDEN", "CREDENTIAL"), AUTH),
    (("NO_RECORDS", "EMPTY"), EMPTY),
)


@dataclass(frozen=True, slots=True)
class Diagnosis:
    """一条同步结论的可读解释。"""

    category: str
    label: str
    #: 数据是否**完整**（partial/empty 之外都为 False；empty 表示"没有新数据"，不是缺失）
    complete: bool
    #: 是否需要用户动作（例如重新授权 / 检查代理）
    action_required: bool

    def as_dict(self) -> dict:
        return {
            "category": self.category,
            "label": self.label,
            "complete": self.complete,
            "action_required": self.action_required,
        }


def categorize(code: str | None, *, status: str | None = None) -> str:
    """把错误码归类；无错误码时按任务状态判断。"""
    if not code:
        if status == "succeeded":
            return "ok"
        if status in {"partial", "cancelled"}:
            return PARTIAL
        return INTERNAL
    upper = code.upper()
    for keywords, category in _KEYWORD_RULES:
        if any(keyword in upper for keyword in keywords):
            return category
    if upper.startswith("T10_"):
        return SHAPE
    return INTERNAL


def diagnose(code: str | None, *, status: str | None = None) -> Diagnosis:
    """给出面向用户的诊断（类别 + 文案 + 是否完整 + 是否需要动作）。"""
    if not code and status == "succeeded":
        return Diagnosis("ok", "同步完成", True, False)
    category = categorize(code, status=status)
    label = _LABELS.get(category, _LABELS[INTERNAL])
    if code:
        label = f"{label}（{code}）"
    return Diagnosis(
        category=category,
        label=label,
        complete=category in {"ok", EMPTY},
        action_required=category in {CONNECTION, AUTH},
    )


__all__ = [
    "AUTH",
    "CONNECTION",
    "Diagnosis",
    "EMPTY",
    "INTERNAL",
    "PARTIAL",
    "SHAPE",
    "categorize",
    "diagnose",
]
