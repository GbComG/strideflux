"""Versioned provider identities, prices and protocol capabilities."""

from dataclasses import asdict, dataclass

from app.core.errors import ConflictError

VERSION = "2026-11-25.1"
FETCHED_AT = "2026-11-25"
DASHSCOPE = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
OPENAI = "https://api.openai.com/v1/chat/completions"
DEEPSEEK = ("https://api.deepseek.com/chat/completions", "https://api.deepseek.com/v1/chat/completions")


@dataclass(frozen=True, slots=True)
class Capabilities:
    tool_calling: bool | None = None
    structured_output: bool | None = None
    streaming: bool | None = None
    context_window: int | None = None
    max_output: int | None = None

    def as_dict(self) -> dict[str, bool | int | None]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class OfficialModel:
    provider: str
    model: str
    aliases: tuple[str, ...]
    endpoints: tuple[str, ...]
    capabilities: Capabilities
    source: str
    currency: str
    input_price: str
    output_price: str
    cached_price: str | None = None
    effective_at: str | None = None
    # Regional/account/schedule dependent billing needs an explicit approved authority.
    billing_verified: bool = False
    off_peak: tuple[str, str, str] | None = None
    capped_output: bool = False


OFFICIAL_MODELS = (
    OfficialModel(
        "dashscope", "qwen-plus-2025-01-25", (), (DASHSCOPE,),
        Capabilities(True, True, True, 131072, 8192),
        "https://help.aliyun.com/zh/model-studio/qwen-plus", "CNY", "0.8", "2",
        billing_verified=True, capped_output=True,
    ),
    OfficialModel(
        "openai", "gpt-4.1-mini-2025-04-14", ("gpt-4.1-mini",), (OPENAI,),
        Capabilities(True, True, True, 1047576, 32768),
        "https://developers.openai.com/api/docs/models/gpt-4.1-mini", "USD", "0.40", "1.60", "0.10",
        billing_verified=True, capped_output=True,
    ),
    OfficialModel(
        "deepseek", "deepseek-flash", ("deepseek-v4-flash", "deepseek-v4-flash-vision-exp"), DEEPSEEK,
        Capabilities(True, False, True, 1048576, 393216),
        "https://api-docs.deepseek.com/zh-cn/quick_start/pricing/", "CNY", "2", "8", "0.04",
        off_peak=("1", "4", "0.02"),
    ),
    OfficialModel(
        "deepseek", "deepseek-v4-pro", (), DEEPSEEK,
        Capabilities(True, False, True, 1048576, 393216),
        "https://api-docs.deepseek.com/zh-cn/quick_start/pricing/", "CNY", "9", "27", "0.30",
        off_peak=("4.5", "13.5", "0.15"),
    ),
)


def official_matches(endpoint: str, model: str, provider: str | None) -> tuple[OfficialModel, ...]:
    return tuple(
        item for item in OFFICIAL_MODELS
        if (provider is None or provider == item.provider) and endpoint in item.endpoints
        and (model == item.model or model in item.aliases)
    )


def capabilities_for(endpoint: str, model: str, provider: str | None) -> Capabilities:
    from app.services.agent_budget_policy import trusted_price_row
    from app.services.agent_cost import PricingUnavailable

    matches = official_matches(endpoint, model, provider)
    if matches:
        return matches[0].capabilities if len(matches) == 1 else Capabilities()
    try:
        row = trusted_price_row(endpoint, model)
    except PricingUnavailable:
        return Capabilities()
    declared = row.get("capabilities")
    if not isinstance(declared, dict):
        declared = {}
    return Capabilities(
        tool_calling=declared.get("tool_calling") if type(declared.get("tool_calling")) is bool else None,
        structured_output=declared.get("structured_output") if type(declared.get("structured_output")) is bool else None,
        streaming=row.get("supports_streaming") is True,
        context_window=declared.get("context_window") if type(declared.get("context_window")) is int else None,
        max_output=declared.get("max_output") if type(declared.get("max_output")) is int else None,
    )


def require_capabilities(capabilities: Capabilities, required: tuple[str, ...], max_tokens: int) -> None:
    missing = [key for key in required if getattr(capabilities, key, None) is not True]
    if missing:
        raise ConflictError(
            "当前模型缺少已验证的任务能力", code="LLM_CAPABILITY_UNSUPPORTED", detail={"required": missing},
        )
    if capabilities.max_output is not None and max_tokens > capabilities.max_output:
        raise ConflictError("请求的输出 Token 超过模型上限", code="LLM_CONTEXT_EXCEEDED")
