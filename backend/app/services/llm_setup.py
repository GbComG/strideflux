"""模型首次配置的服务层：供应商预设、连接测试、配置清空。

边界：
- 预设只是「填地址和常用模型名」的便捷项，不构成兼容性承诺；真实兼容性以连接
  测试结果为准（当前全部预设均为文档声明的 OpenAI 兼容 chat/completions 路由）。
- 连接测试必须经过既有网关 ``LlmGateway.chat``，因此自动带上预算预留、结算和
  调用审计；不另行发起裸 HTTP 请求，也没有任何绕过预算的分支。
- 任何返回给前端的结构都不包含明文 API Key。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from time import perf_counter
from typing import Any
from uuid import uuid4

from sqlalchemy.orm import Session

from app.agent.llm import (
    LlmBadResponseError,
    LlmConfig,
    LlmGateway,
    LlmNotConfiguredError,
    LlmUpstreamError,
    load_llm_config,
    get_llm_gateway,
)
from app.services.agent_budget import BudgetExceeded, BudgetUnavailable, ModelAttempt

# 连接测试的完成上限：只发一条极短消息，避免用真实额度做长回答。
TEST_MAX_TOKENS = 8
TEST_PROMPT = "只回复 OK"


@dataclass(frozen=True, slots=True)
class ProviderPreset:
    id: str
    label: str
    base_url: str
    models: tuple[str, ...]
    note: str
    local: bool = False


# 只收录「兼容 OpenAI /chat/completions + Bearer 鉴权」的地址；全部可被用户改。
PROVIDER_PRESETS: tuple[ProviderPreset, ...] = (
    ProviderPreset("deepseek", "DeepSeek", "https://api.deepseek.com",
                   ("deepseek-flash", "deepseek-v4-pro"), "官方 OpenAI 兼容接口"),
    ProviderPreset("openai", "OpenAI", "https://api.openai.com/v1",
                   ("gpt-4o-mini", "gpt-4o"), "需要可访问的网络环境"),
    ProviderPreset("moonshot", "Moonshot / Kimi", "https://api.moonshot.cn/v1",
                   ("kimi-k2-0711-preview",), "OpenAI 兼容接口"),
    ProviderPreset("zhipu", "智谱 GLM", "https://open.bigmodel.cn/api/paas/v4",
                   ("glm-4.5", "glm-4-flash"), "OpenAI 兼容接口"),
    ProviderPreset("dashscope", "阿里云百炼", "https://dashscope.aliyuncs.com/compatible-mode/v1",
                   ("qwen-plus-2025-01-25", "qwen-plus", "qwen-max"), "北京地域兼容模式接口"),
    ProviderPreset("ark", "火山方舟", "https://ark.cn-beijing.volces.com/api/v3",
                   ("doubao-seed-1-6",), "需填写推理接入点或模型 ID"),
    ProviderPreset("ollama", "Ollama（本机）", "http://127.0.0.1:11434/v1",
                   ("qwen2.5:7b", "llama3.1:8b"), "本机模型，无需联网密钥", local=True),
    ProviderPreset("custom", "自定义 OpenAI 兼容服务", "", (), "自填地址，用于自建网关或其它兼容服务"),
)


def presets_payload() -> list[dict[str, Any]]:
    return [
        {
            "id": p.id,
            "label": p.label,
            "base_url": p.base_url,
            "models": list(p.models),
            "note": p.note,
            "local": p.local,
            # 预设只是地址模板，兼容性必须用连接测试确认。
            "compatibility": "openai_compatible_documented",
        }
        for p in PROVIDER_PRESETS
    ]


class ConnectionTestOutcome(str):
    """连接测试的稳定结果码（契约 components.schemas.LLMConnectionTestResult.status）。"""


@dataclass(frozen=True, slots=True)
class ConnectionTestResult:
    status: str
    error_type: str | None
    message: str
    latency_ms: int
    model: str | None = None
    http_status: int | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "error_type": self.error_type,
            "message": self.message,
            "latency_ms": self.latency_ms,
            "model": self.model,
            "http_status": self.http_status,
        }


_UPSTREAM_BY_STATUS = {
    401: ("auth_failed", "认证失败：API Key 无效或已过期"),
    403: ("auth_failed", "认证被拒绝：该密钥没有访问此模型的权限"),
    404: ("model_not_found", "模型或接口地址不存在：请核对 Base URL 与模型名"),
    429: ("rate_limited", "供应商限流：请求过于频繁或额度已用尽"),
    400: ("provider_error", "供应商拒绝了请求：通常是模型名或参数不适用于该服务"),
}


def _upstream_reason(exc: LlmUpstreamError) -> tuple[str, str, int | None]:
    detail = exc.detail if isinstance(exc.detail, dict) else {}
    status = detail.get("upstream_status")
    reason = detail.get("reason")
    if isinstance(status, int):
        known = _UPSTREAM_BY_STATUS.get(status)
        if known is not None:
            return known[0], known[1], status
        if status >= 500:
            return "provider_error", f"供应商服务异常（HTTP {status}）", status
        return "provider_error", f"供应商返回 HTTP {status}", status
    if reason == "connect":
        return "network_unreachable", "无法连接模型服务：请检查网络、代理与 Base URL", None
    if reason == "timeout":
        return "timeout", "模型服务响应超时：请稍后重试或更换服务地址", None
    return "network_unreachable", exc.message, None


def run_connection_test(
    user_id: int, db: Session, gateway: LlmGateway | None = None, *, config: LlmConfig | None = None,
) -> ConnectionTestResult:
    """用已保存的配置发起一次经预算与审计的最小真实调用。

    开发/测试必须用 Fake Transport 或本地回环服务，不得触发真实供应商账单。
    """
    started = perf_counter()

    def elapsed() -> int:
        return int((perf_counter() - started) * 1000)

    try:
        config = config or load_llm_config(user_id, db)
    except LlmNotConfiguredError as exc:
        return ConnectionTestResult("config_missing", "LLM_NOT_CONFIGURED", exc.message, elapsed())
    except Exception as exc:  # noqa: BLE001 - 配置解析失败也要给稳定结果，不外抛堆栈
        return ConnectionTestResult("invalid_config", type(exc).__name__, "模型配置无法解析，请重新保存", elapsed())

    # 只做格式校验，不联网；不通过就不消耗任何预算。
    if not config.model.strip():
        return ConnectionTestResult("invalid_config", "MODEL_EMPTY", "模型名称为空", elapsed())
    test_config = replace(config, temperature=0.0, max_tokens=TEST_MAX_TOKENS)
    # 台账 run_id 列是 String(36)（按 UUID 设计），前缀必须短到不越界：
    # `ct-` + 32 位 hex = 35 字符，MySQL 严格模式下才不会被 1406 拒绝。
    attempt = ModelAttempt(
        user_id=user_id, run_id=f"ct-{uuid4().hex}", number=1,
        model_profile_id=config.profile_id, provider_key=config.provider_key, task_key="connection_test",
    )

    try:
        response = (gateway or get_llm_gateway()).chat(
            config=test_config,
            attempt=attempt,
            messages=[{"role": "user", "content": TEST_PROMPT}],
            tools=None,
        )
    except BudgetExceeded as exc:
        return ConnectionTestResult("budget_exceeded", "LLM_BUDGET_EXCEEDED", exc.message, elapsed())
    except BudgetUnavailable as exc:
        return ConnectionTestResult("budget_unavailable", "LLM_BUDGET_UNAVAILABLE", exc.message, elapsed())
    except LlmUpstreamError as exc:
        status, message, http_status = _upstream_reason(exc)
        return ConnectionTestResult(status, exc.code, message, elapsed(), http_status=http_status)
    except LlmBadResponseError:
        return ConnectionTestResult(
            "bad_response", "LLM_BAD_RESPONSE",
            "服务可达但返回结构不符合 OpenAI 兼容协议，请确认该地址是否真的兼容", elapsed(),
        )
    except LlmNotConfiguredError as exc:
        return ConnectionTestResult("config_missing", "LLM_NOT_CONFIGURED", exc.message, elapsed())
    except Exception as exc:  # noqa: BLE001 - 未知异常不向用户抛栈
        return ConnectionTestResult("unknown", type(exc).__name__, "连接测试异常，请查看本地日志", elapsed())

    return ConnectionTestResult(
        "ok", None, "连接成功", elapsed(),
        model=response.model or config.model,
    )


__all__ = [
    "ConnectionTestResult",
    "PROVIDER_PRESETS",
    "ProviderPreset",
    "TEST_MAX_TOKENS",
    "presets_payload",
    "run_connection_test",
]
