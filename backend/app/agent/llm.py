"""OpenAI 兼容大模型网关（Agent MVP）。

职责边界：
- 只做协议适配：读取既有 ``user_settings.llm_*``（密钥加密列）或进程环境变量，
  调用 ``POST {base_url}/chat/completions``，返回文本与工具调用意图；
- 不做业务统计或会话写入；通过独立事务预留预算并记录每次请求；
- 密钥只存在于本次调用内存中，不进响应、不进日志、不回显。

配置优先级：用户设置（数据库）> 环境变量 > 内置默认地址。
环境变量键名：``RUNNERDATA_LLM_BASE_URL`` / ``RUNNERDATA_LLM_MODEL`` /
``RUNNERDATA_LLM_API_KEY``；兼容 ``LLM_BASE_URL`` / ``LLM_MODEL`` / ``LLM_API_KEY``；
本机已配置 ``DEEPSEEK_API_KEY`` 时以其为最终兜底（默认 DeepSeek 官方地址）。
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from sqlalchemy.orm import Session

from app.agent.llm_stream import read_chat_stream
from app.core.crypto import decrypt_secret
from app.core.errors import AppError, ErrorCode
from app.core.logging import get_logger
from app.repository import users as users_repo
from app.services import agent_budget
from app.services.agent_budget import ModelAttempt
from app.services.agent_budget_policy import QuoteUnavailable, load_budget_policy
from app.services.agent_cost import PricingUnavailable
from app.services.model_catalog import Capabilities, capabilities_for, require_capabilities

logger = get_logger("runnerdata.agent.llm")

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"
DEFAULT_TIMEOUT_S = 45.0
DEFAULT_TEMPERATURE = 0.2
DEFAULT_MAX_TOKENS = 1200


class LlmNotConfiguredError(AppError):
    """没有可用的模型连接配置：不发起任何调用，也不伪造回答。"""

    status_code = 409
    code = ErrorCode.LLM_NOT_CONFIGURED


class LlmUpstreamError(AppError):
    """上游不可达、超时或返回非 2xx。"""

    status_code = 502
    code = ErrorCode.LLM_UPSTREAM_ERROR


class LlmBadResponseError(AppError):
    """上游 2xx 但响应结构不符合 OpenAI 兼容协议。"""

    status_code = 502
    code = ErrorCode.LLM_BAD_RESPONSE


@dataclass(frozen=True, slots=True)
class LlmConfig:
    base_url: str
    model: str
    api_key: str = field(repr=False, default="")
    temperature: float = DEFAULT_TEMPERATURE
    max_tokens: int = DEFAULT_MAX_TOKENS
    timeout_s: float = DEFAULT_TIMEOUT_S
    source: str = "environment"
    profile_id: int | None = None
    provider_key: str | None = None
    capabilities: Capabilities | None = None


@dataclass(frozen=True, slots=True)
class LlmToolCall:
    id: str
    name: str
    arguments: str
    raw: dict[str, Any]


@dataclass(frozen=True, slots=True)
class LlmResponse:
    content: str
    tool_calls: list[LlmToolCall]
    finish_reason: str
    usage: dict[str, Any]
    model: str


def _env(*names: str) -> str:
    for name in names:
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return ""


def _normalize_base_url(raw: str) -> str:
    candidate = raw.strip().rstrip("/")
    if not candidate:
        raise LlmNotConfiguredError("模型 Base URL 为空")
    if candidate.endswith("/chat/completions"):
        endpoint = candidate
        base_for_check = candidate[: -len("/chat/completions")]
    else:
        endpoint = f"{candidate}/chat/completions"
        base_for_check = candidate
    parts = urlsplit(base_for_check)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise LlmNotConfiguredError("模型 Base URL 必须是 http(s) 地址")
    return endpoint


def _host_of(base_url: str) -> str:
    parts = urlsplit(base_url)
    return parts.hostname or "unknown"


def load_llm_config(user_id: int, db: Session) -> LlmConfig:
    """按「数据库设置 → 环境变量」解析实际可用的模型连接。

    数据库只读取加密密钥列并在内存中解密；任何缺失都返回明确错误，
    绝不降级成“凭常识回答”。
    """
    from app.repository import model_profiles as profile_repo
    from app.services.model_profiles import config_from_profile

    profile = profile_repo.system_profile(user_id, db)
    if profile is not None:
        return config_from_profile(profile)
    if profile_repo.has_profiles(user_id, db):
        raise LlmNotConfiguredError("请在系统设置中选择全局默认模型")
    row = users_repo.get_settings(user_id, db)

    db_base = (row.llm_base_url or "").strip() if row is not None else ""
    db_model = (row.llm_model or "").strip() if row is not None else ""
    db_key = ""
    if row is not None and row.llm_api_key_enc:
        try:
            db_key = decrypt_secret(row.llm_api_key_enc).strip()
        except AppError:
            # 解密失败说明根密钥变更或密文损坏；不尝试环境变量接管，避免静默换号。
            raise LlmNotConfiguredError("已保存的模型密钥无法解密，请重新写入模型配置")
    env_base = _env("RUNNERDATA_LLM_BASE_URL", "LLM_BASE_URL")
    env_model = _env("RUNNERDATA_LLM_MODEL", "LLM_MODEL")
    env_key = _env("RUNNERDATA_LLM_API_KEY", "LLM_API_KEY")
    deepseek_key = _env("DEEPSEEK_API_KEY")

    base_url = db_base or env_base
    model = db_model or env_model
    api_key = db_key or env_key or deepseek_key
    source = "user_settings" if db_key or db_base or db_model else "environment"

    if api_key and not base_url:
        base_url = DEFAULT_BASE_URL
    if api_key and not model:
        model = DEFAULT_MODEL
    if not (base_url and model and api_key):
        raise LlmNotConfiguredError(
            "尚未配置可用的模型服务：需要 Base URL、模型名与 API Key（可在系统设置写入或由服务端环境变量提供）"
        )

    temperature = DEFAULT_TEMPERATURE
    max_tokens = DEFAULT_MAX_TOKENS
    if row is not None:
        if row.llm_temperature is not None:
            temperature = float(row.llm_temperature)
        if row.llm_max_tokens is not None:
            max_tokens = int(row.llm_max_tokens)

    return LlmConfig(
        base_url=_normalize_base_url(base_url),
        model=model,
        api_key=api_key,
        temperature=temperature,
        max_tokens=max_tokens,
        timeout_s=DEFAULT_TIMEOUT_S,
        source=source,
    )


def _read_body(response: httpx.Response, body: dict[str, Any]) -> None:
    try:
        parsed = response.json()
    except ValueError:
        return
    if isinstance(parsed, dict):
        body.update(parsed)


class LlmGateway:
    """OpenAI 兼容 ``/chat/completions`` 网关（同步实现，供 FastAPI 线程池调用）。"""

    def chat(
        self,
        *,
        config: LlmConfig,
        attempt: ModelAttempt,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> LlmResponse:
        payload: dict[str, Any] = {
            "model": config.model,
            "messages": messages,
            "temperature": config.temperature,
            "max_tokens": config.max_tokens,
            "stream": False,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        endpoint = _normalize_base_url(config.base_url)
        capabilities = config.capabilities or capabilities_for(endpoint, config.model, config.provider_key)
        require_capabilities(capabilities, attempt.required_capabilities, config.max_tokens)
        streaming = False
        policy_error = None
        try:
            policy = load_budget_policy(endpoint, config.model, config.provider_key, attempt.user_id)
            streaming = (
                attempt.conversation_id is not None and policy.supports_streaming
                and capabilities.streaming is not False
            )
            if streaming:
                payload["stream"] = True
                payload["stream_options"] = {"include_usage": True}
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
            if capabilities.context_window is not None and len(encoded) + config.max_tokens > capabilities.context_window:
                raise AppError("请求超出模型上下文限制", code="LLM_CONTEXT_EXCEEDED", status_code=409)
            if len(encoded) > policy.max_request_bytes:
                policy = None
        except QuoteUnavailable as exc:
            policy = None
            policy_error = str(exc)
        except (PricingUnavailable, TypeError, ValueError):
            policy = None
        try:
            record = agent_budget.reserve(attempt, config.model, config.max_tokens, policy)
        except agent_budget.BudgetUnavailable:
            if policy_error:
                raise agent_budget.BudgetUnavailable(policy_error) from None
            raise
        headers = {
            "Authorization": f"Bearer {config.api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream" if streaming else "application/json",
        }
        started = time.perf_counter()
        body: dict[str, Any] = {}
        state = "unknown"
        code = "LLM_OUTCOME_UNKNOWN"
        try:
            try:
                if streaming:
                    with httpx.stream("POST", endpoint, content=encoded, headers=headers, timeout=config.timeout_s) as response:
                        if response.is_success and response.headers.get("content-type", "").split(";", 1)[0].strip().lower() == "text/event-stream":
                            read_chat_stream(response, body)
                        else:
                            response.read()
                            _read_body(response, body)
                else:
                    response = httpx.post(endpoint, content=encoded, headers=headers, timeout=config.timeout_s)
                    _read_body(response, body)
            except (httpx.ConnectTimeout, httpx.ConnectError, httpx.PoolTimeout):
                state, code = "cancelled", ErrorCode.LLM_UPSTREAM_ERROR
                raise LlmUpstreamError("无法连接模型服务", detail={"reason": "connect"}) from None
            except httpx.TimeoutException:
                state, code = "timeout", ErrorCode.LLM_UPSTREAM_ERROR
                raise LlmUpstreamError("模型服务响应超时，实际用量待确认", detail={"reason": "timeout"}) from None
            except httpx.HTTPError:
                raise LlmUpstreamError("模型请求中断，实际用量待确认", detail={"reason": "interrupted"}) from None
            state, code = "failed", ErrorCode.LLM_UPSTREAM_ERROR
            if not 200 <= response.status_code < 300:
                raise LlmUpstreamError(f"模型服务返回 HTTP {response.status_code}",
                                       detail={"upstream_status": response.status_code})
            code = ErrorCode.LLM_BAD_RESPONSE
            try:
                result = self._parse(body)
            except (ValueError, KeyError, IndexError, TypeError, AttributeError):
                raise LlmBadResponseError("模型响应结构不符合 OpenAI 兼容协议") from None
            state, code = "success", None
            return result
        finally:
            raw_usage = body.get("usage")
            if state in {"unknown", "timeout"} and isinstance(raw_usage, dict):
                # An explicit stream usage trailer is the final aggregate, even if DONE was lost.
                state = "failed"
            response_model = body.get("model")
            agent_budget.finish(
                attempt, record, status=state, error_code=code,
                usage=raw_usage if isinstance(raw_usage, dict) else None,
                response_model=response_model if isinstance(response_model, str) else None,
                latency_ms=min(2**31-1, int((time.perf_counter() - started) * 1000)),
            )
            self._log(config, started, state)

    @staticmethod
    def _parse(body: dict[str, Any]) -> LlmResponse:
        choice = body["choices"][0]
        message = choice["message"]

        tool_calls: list[LlmToolCall] = []
        for raw in message.get("tool_calls") or []:
            function = (raw or {}).get("function") or {}
            name = str(function.get("name") or "")
            arguments = function.get("arguments")
            if isinstance(arguments, (dict, list)):
                arguments_text = json.dumps(arguments, ensure_ascii=False)
            elif isinstance(arguments, str):
                arguments_text = arguments
            else:
                arguments_text = "{}"
            if not name:
                continue
            call_id = str(raw.get("id") or f"call_{uuid4().hex[:12]}")
            tool_calls.append(
                LlmToolCall(
                    id=call_id,
                    name=name,
                    arguments=arguments_text,
                    raw={
                        "id": call_id,
                        "type": "function",
                        "function": {"name": name, "arguments": arguments_text},
                    },
                )
            )

        raw_usage = body.get("usage")
        usage = raw_usage if isinstance(raw_usage, dict) else {}
        return LlmResponse(
            content=(message.get("content") or "").strip(),
            tool_calls=tool_calls,
            finish_reason=str(choice.get("finish_reason") or ""),
            usage=usage,
            model=str(body.get("model") or ""),
        )

    @staticmethod
    def _log(config: LlmConfig, started: float, status: str, **extra: Any) -> None:
        fields = {
            "model": config.model,
            "base_host": _host_of(config.base_url),
            "config_source": config.source,
            "status": status,
            "duration_ms": int((time.perf_counter() - started) * 1000),
        }
        fields.update({key: value for key, value in extra.items() if value is not None})
        logger.info("llm_call", extra={"extra_fields": fields})


_gateway: LlmGateway | None = None


def get_llm_gateway() -> LlmGateway:
    global _gateway
    if _gateway is None:
        _gateway = LlmGateway()
    return _gateway


__all__ = [
    "DEFAULT_BASE_URL",
    "DEFAULT_MODEL",
    "LlmBadResponseError",
    "LlmConfig",
    "LlmGateway",
    "LlmNotConfiguredError",
    "LlmResponse",
    "LlmToolCall",
    "LlmUpstreamError",
    "get_llm_gateway",
    "load_llm_config",
]
