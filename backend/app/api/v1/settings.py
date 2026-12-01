"""系统设置端点：契约 docs/contracts/openapi.yaml → /settings、/settings/llm。

结构严格按契约：{preferences: {...}, llm: {base_url, model, api_key_configured, ...}}。
API Key 只写入加密列，永不回显、不进日志。
模型配置的生命周期（读取 / 保存 / 测试 / 删除）与供应商预设都在这里，供首次初始化
向导与设置页共用同一套接口。
"""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1.deps import CurrentUser, DbSession
from app.core.credential_key import root_key_status
from app.repository import model_profiles as profile_repo, users as users_repo
from app.services import model_profiles as profiles
from app.schemas.user import (
    LlmConnectionTestResult,
    LlmProviderPresetList,
    LlmSettingsStatus,
    LlmSettingsUpdate,
    SettingsOut,
    SettingsUpdate,
)
from app.services.llm_setup import presets_payload, run_connection_test

router = APIRouter(tags=["settings"])


def _out(row, active, has_profiles: bool) -> SettingsOut:
    status = root_key_status()
    llm = LlmSettingsStatus(
        root_key_configured=status.configured,
        root_key_source=status.source,
    )
    if active is not None:
        llm = LlmSettingsStatus(
            base_url=active.base_url,
            model=active.model,
            api_key_configured=bool(active.api_key_enc),
            temperature=float(active.temperature) if active.temperature is not None else None,
            max_tokens=active.max_tokens,
            root_key_configured=status.configured,
            root_key_source=status.source,
        )
    llm.has_model_profiles = has_profiles
    # 内部状态（如只读能力包 `_capability_bundle`）不属于用户偏好，不通过本接口暴露。
    preferences = {
        key: value for key, value in ((row.preferences_json if row is not None else None) or {}).items()
        if not str(key).startswith("_")
    }
    return SettingsOut(preferences=preferences, llm=llm)


@router.get("/settings", response_model=SettingsOut, summary="读取用户界面与分析偏好（不返回密钥）")
def get_settings_endpoint(user: CurrentUser, db: DbSession) -> SettingsOut:
    return _out(
        users_repo.get_settings(user.user_id, db),
        profile_repo.system_profile(user.user_id, db),
        profile_repo.has_profiles(user.user_id, db),
    )


@router.put("/settings", response_model=SettingsOut, summary="更新用户界面与分析偏好")
def put_settings(user: CurrentUser, db: DbSession, payload: SettingsUpdate) -> SettingsOut:
    data = payload.model_dump(exclude_unset=True, exclude_none=True)
    if "preferences" in data:
        # 保留内部状态键：用户改偏好不得把只读能力包等内部记录冲掉。
        existing = users_repo.get_settings(user.user_id, db)
        internal = {
            key: value for key, value in ((existing.preferences_json if existing else None) or {}).items()
            if str(key).startswith("_")
        }
        data["preferences_json"] = {**internal, **(data.pop("preferences") or {})}
    users_repo.upsert_settings(user.user_id, db, data)
    return get_settings_endpoint(user, db)


@router.put("/settings/llm", response_model=SettingsOut, summary="更新大模型连接配置（密钥只接收、不回显）")
def put_llm_settings(user: CurrentUser, db: DbSession, payload: LlmSettingsUpdate) -> SettingsOut:
    profiles.update_legacy(user.user_id, db, payload)
    return get_settings_endpoint(user, db)


@router.delete("/settings/llm", response_model=SettingsOut, summary="删除系统默认模型配置")
def delete_llm_settings(user: CurrentUser, db: DbSession) -> SettingsOut:
    profiles.delete_legacy(user.user_id, db)
    return get_settings_endpoint(user, db)


@router.get("/settings/llm/presets", response_model=LlmProviderPresetList,
            summary="模型供应商预设（地址模板，不代表兼容性承诺）")
def get_llm_presets(user: CurrentUser) -> LlmProviderPresetList:
    return LlmProviderPresetList(presets=presets_payload())


@router.post("/settings/llm/test", response_model=LlmConnectionTestResult,
             summary="用已保存配置发起一次经预算与审计的最小连接测试")
def test_llm_settings(user: CurrentUser, db: DbSession) -> LlmConnectionTestResult:
    active = profile_repo.system_profile(user.user_id, db)
    result = profiles.test_connection(user.user_id, db, active.id) if active else run_connection_test(user.user_id, db)
    return LlmConnectionTestResult(**result.as_dict())
