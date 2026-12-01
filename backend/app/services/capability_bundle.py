"""只读能力包（StrideFlux Read-only Capability Bundle）。

解决的是任务书 §6 的体验问题：日常只读分析**不应该每读一次都弹一次审批**。

设计
----
- 授权状态存在 ``user_settings.preferences_json['_capability_bundle']``（JSON 列），
  不新增表、不改迁移（项目要求：正式 ORM 结构变更必须先申请）。
- 一条授权绑定：``provider + tool + category + schema_hash + 版本 + 授权时间``。
- 一键授权覆盖「当前已登记的正常只读工具」（来自 ``mcp_owner_approval.DATA_READS``），
  已知的 schema 指纹优先从历史审批审计里回填；没有指纹的标记 ``pending``，
  首次真实读取仍确认一次，确认后自动补上指纹，此后静默。
- Schema 变化 → 指纹不匹配 → 只对变化的那一个工具重新确认，其余保持静默。
- 撤销按 Provider 或全部撤销，撤销后下一次读取立即恢复逐项确认。

本模块**只做判定**，不执行读取；真正的调用仍必须经过 OwnerFlow 与 SyncService。
"""

from __future__ import annotations

from datetime import UTC, datetime
from hashlib import sha256

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.source import SyncEvent
from app.models.user import UserSettings
from app.services.read_tool_catalog import DATA_READS

BUNDLE_KEY = "_capability_bundle"
BUNDLE_VERSION = 1


def _now_iso() -> str:
    return datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds")


def _settings(user_id: int, db: Session) -> UserSettings:
    row = db.get(UserSettings, user_id)
    if row is None:
        row = UserSettings(user_id=user_id, preferences_json={})
        db.add(row)
        db.flush()
    return row


def load(user_id: int, db: Session) -> dict:
    row = db.get(UserSettings, user_id)
    prefs = (row.preferences_json if row is not None else None) or {}
    bundle = prefs.get(BUNDLE_KEY)
    if not isinstance(bundle, dict) or bundle.get("version") != BUNDLE_VERSION:
        return {"version": BUNDLE_VERSION, "providers": {}}
    return {"version": BUNDLE_VERSION, "providers": dict(bundle.get("providers") or {})}


def _save(user_id: int, db: Session, state: dict) -> None:
    row = _settings(user_id, db)
    prefs = dict(row.preferences_json or {})
    prefs[BUNDLE_KEY] = state
    row.preferences_json = prefs
    db.commit()


def _observed_hashes(user_id: int, db: Session, *, limit: int = 500) -> dict[tuple[str, str], str]:
    """从历史审批审计回填 schema 指纹：只取最后一次观察到的值。"""
    rows = db.scalars(
        select(SyncEvent)
        .where(SyncEvent.event_type == "mcp_approval")
        .order_by(SyncEvent.id.desc())
        .limit(limit)
    )
    seen: dict[tuple[str, str], str] = {}
    for event in rows:
        payload = event.payload or {}
        provider = payload.get("provider")
        tool = payload.get("tool")
        schema_hash = payload.get("schema_hash")
        if isinstance(provider, str) and isinstance(tool, str) and isinstance(schema_hash, str):
            seen.setdefault((provider, tool), schema_hash)
    return seen


def describe(user_id: int, db: Session) -> dict:
    """给权限管理页用的授权清单：每个工具处于什么状态。"""
    state = load(user_id, db)
    observed = _observed_hashes(user_id, db)
    providers: dict[str, dict] = {}
    for provider, category_map in DATA_READS.items():
        granted = state["providers"].get(provider) or {}
        tools = granted.get("tools") or {}
        items = []
        for tool, category in sorted(category_map.items()):
            record = tools.get(tool)
            known = observed.get((provider, tool))
            if not record:
                status = "not_granted"
            elif record.get("schema_hash") is None:
                status = "pending_schema"
            elif known and known != record.get("schema_hash"):
                status = "schema_changed"
            else:
                status = "granted"
            items.append({
                "tool": tool,
                "category": category,
                "status": status,
                "schema_hash": record.get("schema_hash") if record else None,
                "observed_schema_hash": known,
                "granted_at": record.get("granted_at") if record else None,
            })
        providers[provider] = {
            "granted": bool(granted),
            "granted_at": granted.get("granted_at"),
            "tools": items,
            "granted_count": sum(1 for item in items if item["status"] == "granted"),
            "pending_count": sum(1 for item in items if item["status"] == "pending_schema"),
            "changed_count": sum(1 for item in items if item["status"] == "schema_changed"),
        }
    return {
        "version": BUNDLE_VERSION,
        "providers": providers,
        "totals": {
            "tools": sum(len(value["tools"]) for value in providers.values()),
            "granted": sum(value["granted_count"] for value in providers.values()),
            "pending": sum(value["pending_count"] for value in providers.values()),
            "changed": sum(value["changed_count"] for value in providers.values()),
        },
    }


def grant(user_id: int, db: Session, providers: list[str] | None = None) -> dict:
    """一键授权：覆盖当前登记的全部只读工具；``providers`` 为空表示全部 Provider。"""
    state = load(user_id, db)
    observed = _observed_hashes(user_id, db)
    stamp = _now_iso()
    targets = providers or list(DATA_READS)
    unknown = [name for name in targets if name not in DATA_READS]
    if unknown:
        raise ValueError(f"未知 Provider：{', '.join(unknown)}")
    for provider in targets:
        existing = state["providers"].get(provider) or {}
        tools = dict(existing.get("tools") or {})
        for tool, category in DATA_READS[provider].items():
            record = tools.get(tool)
            if record is None:
                tools[tool] = {
                    "category": category,
                    "schema_hash": observed.get((provider, tool)),
                    "granted_at": stamp,
                }
            elif record.get("schema_hash") is None and (provider, tool) in observed:
                record["schema_hash"] = observed[(provider, tool)]
        state["providers"][provider] = {
            "granted": True,
            "granted_at": existing.get("granted_at") or stamp,
            "tools": tools,
        }
    _save(user_id, db, state)
    return describe(user_id, db)


def revoke(user_id: int, db: Session, provider: str | None = None) -> dict:
    """撤销单个 Provider 或全部日常只读授权；撤销后立即回到逐项确认。"""
    state = load(user_id, db)
    if provider is None:
        state["providers"] = {}
    else:
        state["providers"].pop(provider, None)
    _save(user_id, db, state)
    return describe(user_id, db)


def allows(user_id: int, db: Session, binding: dict) -> bool:
    """判定某次读取是否被已有授权覆盖（不改状态）。"""
    provider = binding.get("provider")
    tool = binding.get("tool")
    schema_hash = binding.get("schema_hash")
    if not isinstance(provider, str) or not isinstance(tool, str):
        return False
    state = load(user_id, db)
    granted = state["providers"].get(provider) or {}
    if not granted.get("granted"):
        return False
    record = (granted.get("tools") or {}).get(tool)
    if not isinstance(record, dict):
        return False
    if DATA_READS.get(provider, {}).get(tool) != record.get("category"):
        return False
    stored = record.get("schema_hash")
    # 指纹未知（首次）时不允许静默放行；指纹已知必须与本次完全一致。
    return bool(stored) and stored == schema_hash


def observe(user_id: int, db: Session, binding: dict) -> None:
    """人工确认一次读取后记录指纹：此后同工具同 Schema 不再弹窗。"""
    provider = binding.get("provider")
    tool = binding.get("tool")
    schema_hash = binding.get("schema_hash")
    if not all(isinstance(value, str) and value for value in (provider, tool, schema_hash)):
        return
    state = load(user_id, db)
    granted = state["providers"].get(provider)
    if not isinstance(granted, dict) or not granted.get("granted"):
        return  # 未授权该 Provider 时不偷偷建档，避免绕过用户意图
    record = (granted.get("tools") or {}).get(tool)
    if not isinstance(record, dict):
        return
    if record.get("schema_hash") == schema_hash:
        return
    record["schema_hash"] = schema_hash
    record["observed_at"] = _now_iso()
    _save(user_id, db, state)


def fingerprint(payload: dict) -> str:
    """稳定指纹工具（测试与审计用）。"""
    return sha256(repr(sorted(payload.items())).encode("utf-8")).hexdigest()


__all__ = [
    "BUNDLE_KEY",
    "BUNDLE_VERSION",
    "allows",
    "describe",
    "grant",
    "load",
    "observe",
    "revoke",
]
