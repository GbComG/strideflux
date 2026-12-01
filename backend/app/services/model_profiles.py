"""Profile lifecycle, global default, and request configuration snapshots."""

from datetime import datetime, timezone
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidTag
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.crypto import decrypt_secret, encrypt_secret
from app.core.errors import AppError, ConflictError, NotFoundError, ValidationAppError
from app.models.model_profile import ModelProfile
from app.repository import model_profiles as repo, users as users_repo
from app.schemas.model_profile import ProfileCreate, ProfileOut, ProfilePatch
from app.schemas.user import LlmSettingsUpdate


def profile_out(row: ModelProfile) -> ProfileOut:
    return ProfileOut(
        id=row.id, name=row.name, provider_key=row.provider_key, base_url=row.base_url, model=row.model,
        api_key_configured=bool(row.api_key_enc), api_key_masked="••••••••" if row.api_key_enc else None,
        temperature=row.temperature, max_tokens=row.max_tokens, enabled=row.enabled,
        connection_status=row.connection_status, tested_at=row.tested_at,
        created_at=row.created_at, updated_at=row.updated_at,
    )


def profile_or_404(user_id: int, db: Session, profile_id: int) -> ModelProfile:
    row = repo.get_profile(user_id, db, profile_id)
    if row is None:
        raise NotFoundError("找不到模型配置", code="LLM_PROFILE_NOT_FOUND")
    return row


def _timestamp() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def infer_provider(base_url: str) -> str:
    from app.agent.llm import _normalize_base_url
    from app.services.llm_setup import PROVIDER_PRESETS

    endpoint = _normalize_base_url(base_url)
    for preset in PROVIDER_PRESETS:
        if preset.base_url and _normalize_base_url(preset.base_url) == endpoint:
            return preset.id
    return "custom"


def config_from_profile(row: ModelProfile):
    from app.agent.llm import (
        DEFAULT_MAX_TOKENS, DEFAULT_TEMPERATURE, LlmConfig, LlmNotConfiguredError, _normalize_base_url,
    )

    if not row.enabled:
        raise ConflictError("模型配置已停用", code="LLM_PROFILE_DISABLED")
    if not row.base_url or not row.model:
        raise LlmNotConfiguredError("请补全此模型配置的服务地址与模型名称")
    # Revalidate migrated addresses before sending credentials to them.
    try:
        safe_url = LlmSettingsUpdate._valid_base_url(row.base_url)
        endpoint = _normalize_base_url(safe_url)
    except (ValueError, AppError):
        raise LlmNotConfiguredError("已保存的模型服务地址无效，请重新保存") from None
    try:
        key = decrypt_secret(row.api_key_enc).strip() if row.api_key_enc else ""
    except (AppError, InvalidTag, ValueError):
        raise LlmNotConfiguredError("已保存的模型密钥无法解密，请重新写入模型配置") from None
    if not key and urlsplit(endpoint).hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise LlmNotConfiguredError("请为此模型配置保存 API Key")
    provider = infer_provider(safe_url) if row.legacy_imported and row.provider_key == "custom" else row.provider_key
    return LlmConfig(
        base_url=endpoint, model=row.model, api_key=key,
        temperature=float(row.temperature) if row.temperature is not None else DEFAULT_TEMPERATURE,
        max_tokens=row.max_tokens if row.max_tokens is not None else DEFAULT_MAX_TOKENS,
        source="model_profile", profile_id=row.id, provider_key=provider,
    )


def _flush(db: Session) -> None:
    try:
        db.flush()
    except IntegrityError:
        raise ConflictError("模型配置名称已存在", code="LLM_PROFILE_NAME_EXISTS") from None


def _apply(row: ModelProfile, data: dict, key: str | None) -> None:
    if key and not key.strip():
        raise ValidationAppError("API Key 不能为空白")
    for field in ("name", "provider_key", "base_url", "model", "enabled"):
        if field in data and data[field] is None:
            raise ValidationAppError("配置字段不能为空")
    base = data.get("base_url")
    if base and row.base_url and base.rstrip("/") != row.base_url.rstrip("/") and row.api_key_enc and not key:
        from app.agent.llm import _normalize_base_url

        if _normalize_base_url(base) != _normalize_base_url(row.base_url):
            raise ValidationAppError("修改服务地址时，请重新输入该地址的 API Key")
    connection_fields = {"base_url", "provider_key", "model", "temperature", "max_tokens", "enabled"}
    if key or any(getattr(row, field) != data[field] for field in connection_fields & data.keys()):
        row.connection_status = None
        row.tested_at = None
        row.revision = (row.revision or 0) + 1
    for field, value in data.items():
        setattr(row, field, value)
    if key:
        row.api_key_enc = encrypt_secret(key.strip())
    row.updated_at = _timestamp()


def create(user_id: int, db: Session, payload: ProfileCreate) -> ModelProfile:
    repo.serialize_writes(user_id, db)
    row = ModelProfile(user_id=user_id)
    _apply(row, payload.model_dump(exclude={"api_key"}), payload.api_key.get_secret_value() if payload.api_key else None)
    db.add(row)
    _flush(db)
    # 第一条启用的模型配置若还没有任何全局默认，直接成为默认：这样“配置并启用”就等于
    # “Agent 可用”，不会出现模型列表里明明有启用项、对话却报“尚未配置可用模型”的割裂状态。
    if row.enabled and repo.route(user_id, db, "system") is None:
        repo.assign(user_id, db, row.id)
    return row


def edit(user_id: int, db: Session, profile_id: int, payload: ProfilePatch) -> ModelProfile:
    repo.serialize_writes(user_id, db)
    row = profile_or_404(user_id, db, profile_id)
    _apply(row, payload.model_dump(exclude_unset=True, exclude={"api_key"}), payload.api_key.get_secret_value() if payload.api_key else None)
    _flush(db)
    # 与新建同口径：把唯一/第一个启用的配置启用时，如果还没有全局默认，就补上默认路由。
    if row.enabled and repo.route(user_id, db, "system") is None:
        repo.assign(user_id, db, row.id)
    return row


def set_default(user_id: int, db: Session, profile_id: int) -> None:
    repo.serialize_writes(user_id, db)
    row = profile_or_404(user_id, db, profile_id)
    if not row.enabled:
        raise ConflictError("请先启用模型配置", code="LLM_PROFILE_DISABLED")
    repo.assign(user_id, db, profile_id)


_LEGACY_FIELDS = dict.fromkeys(("llm_base_url", "llm_model", "llm_api_key_enc", "llm_temperature", "llm_max_tokens"))


def _delete(user_id: int, db: Session, row: ModelProfile) -> None:
    references = [link for link in repo.routes(user_id, db) if link.profile_id == row.id]
    if references:
        raise ConflictError(
            "模型仍有路由分配，请先更换或清除分配", code="LLM_PROFILE_IN_USE",
            detail=[{"scope": link.scope, "agent_key": link.agent_key, "task_key": link.task_key} for link in references],
        )
    if row.legacy_imported:
        users_repo.upsert_settings(user_id, db, _LEGACY_FIELDS)
    db.delete(row)
    db.flush()


def delete(user_id: int, db: Session, profile_id: int) -> None:
    repo.serialize_writes(user_id, db)
    _delete(user_id, db, profile_or_404(user_id, db, profile_id))


def update_legacy(user_id: int, db: Session, payload: LlmSettingsUpdate) -> None:
    repo.serialize_writes(user_id, db)
    row = repo.system_profile(user_id, db)
    if row is None:
        names = {profile.name.casefold() for profile in repo.list_profiles(user_id, db)}
        name = "默认配置"
        suffix = 2
        while name.casefold() in names:
            name = f"默认配置 {suffix}"
            suffix += 1
        row = ModelProfile(user_id=user_id, name=name, enabled=True)
        db.add(row)
    values = payload.model_dump(exclude={"api_key"}, exclude_none=True)
    values["provider_key"] = infer_provider(payload.base_url)
    _apply(row, values, payload.api_key)
    _flush(db)
    repo.assign(user_id, db, row.id)


def delete_legacy(user_id: int, db: Session) -> None:
    repo.serialize_writes(user_id, db)
    link = repo.route(user_id, db, "system")
    if link:
        row = profile_or_404(user_id, db, link.profile_id)
        db.delete(link)
        db.flush()
        _delete(user_id, db, row)
    users_repo.upsert_settings(user_id, db, _LEGACY_FIELDS)


def test_connection(user_id: int, db: Session, profile_id: int):
    from app.agent.llm import LlmNotConfiguredError
    from app.services.llm_setup import ConnectionTestResult, run_connection_test

    row = profile_or_404(user_id, db, profile_id)
    revision = row.revision
    try:
        config = config_from_profile(row)
    except (LlmNotConfiguredError, ConflictError) as exc:
        result = ConnectionTestResult("config_missing", exc.code, exc.message, 0)
    else:
        db.rollback()
        result = run_connection_test(user_id, db, config=config)
    repo.connection_result(user_id, db, profile_id, revision, result.status, _timestamp())
    return result
