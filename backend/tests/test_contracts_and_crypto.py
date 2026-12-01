"""仓储签名约束、凭证加密、心率区间与契约检查器的自检。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = BACKEND_DIR / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def test_repository_functions_all_take_user_id_first():
    import scan_repository_user_id as scanner

    violations, checked = scanner.scan()
    assert checked >= 20
    assert violations == [], [f"{v.file}:{v.line} {v.function}" for v in violations]


def test_scanner_detects_deliberate_violation():
    import scan_repository_user_id as scanner

    fixture = BACKEND_DIR / "tests" / "fixtures" / "repository_violation"
    violations, _ = scanner.scan(only_dirs=[fixture])
    names = {v.function for v in violations}
    assert {"list_everything", "get_one"} <= names
    assert "list_scoped" not in names


def test_secret_roundtrip_and_mask(monkeypatch):
    from app.core import crypto

    key = crypto.generate_key()
    monkeypatch.setenv("APP_ENCRYPTION_KEY", key)
    from app.core.config import get_settings

    get_settings.cache_clear()
    try:
        blob = crypto.encrypt_secret("super-secret-key")
        assert b"super-secret-key" not in blob
        assert crypto.decrypt_secret(blob) == "super-secret-key"
        assert crypto.mask_secret("super-secret-key").endswith("-key")
        tampered = bytearray(blob)
        tampered[-1] ^= 0xFF
        with pytest.raises(Exception):
            crypto.decrypt_secret(bytes(tampered))
    finally:
        monkeypatch.delenv("APP_ENCRYPTION_KEY", raising=False)
        get_settings.cache_clear()


def test_encryption_requires_key(monkeypatch):
    from app.core import crypto
    from app.core.config import get_settings

    monkeypatch.setenv("APP_ENCRYPTION_KEY", "")
    get_settings.cache_clear()
    try:
        with pytest.raises(Exception):
            crypto.encrypt_secret("x")
    finally:
        get_settings.cache_clear()


class _Profile:
    def __init__(self, **kwargs):
        self.hr_zone_model = kwargs.get("hr_zone_model", "percent_max")
        self.hr_max = kwargs.get("hr_max")
        self.hr_rest = kwargs.get("hr_rest")
        self.hr_lthr = kwargs.get("hr_lthr")
        self.hr_zones = kwargs.get("hr_zones")
        self.hr_zones_json = kwargs.get("hr_zones")


def test_hr_zone_baseline_gate():
    import pytest

    from app.services.hr_zones import (
        DEFAULT_HR_ZONE_MODEL,
        can_compute_hr_zones,
        compute_hr_zones,
        missing_baseline_reason,
        zone_model,
        zone_of,
    )

    assert DEFAULT_HR_ZONE_MODEL == "karvonen"
    assert can_compute_hr_zones(None) is False

    legacy = _Profile()  # 旧默认 percent_max，且没有任何心率基线
    assert zone_model(legacy) == "karvonen"
    assert can_compute_hr_zones(legacy) is False
    assert "hr_max" in missing_baseline_reason(legacy)

    # 只有最大心率：HRR 不可计算，必须明确要求补静息心率，不得回退到最大心率百分比
    only_max = _Profile(hr_max=190)
    assert can_compute_hr_zones(only_max) is False
    assert "hr_rest" in missing_baseline_reason(only_max)
    with pytest.raises(ValueError):
        compute_hr_zones(only_max)

    profile = _Profile(hr_max=190, hr_rest=50)  # HRR = 140
    zones = compute_hr_zones(profile)
    assert [z["zone"] for z in zones] == ["Z1", "Z2", "Z3", "Z4", "Z5"]
    assert [z["lower_bpm"] for z in zones] == [120, 134, 148, 162, 176]
    assert [z["upper_bpm"] for z in zones] == [134, 148, 162, 176, 190]
    # 区间边界连续，既不重叠也不遗漏
    assert all(a["upper_bpm"] == b["lower_bpm"] for a, b in zip(zones, zones[1:]))
    # 归类使用未舍入边界：[下界, 上界)；超过上限仍归 Z5，低于 Z1 下界不归区
    assert zone_of(119, zones) is None
    assert zone_of(120, zones) == "Z1"
    assert zone_of(133.9, zones) == "Z1"
    assert zone_of(134, zones) == "Z2"
    assert zone_of(189, zones) == "Z5"
    assert zone_of(220, zones) == "Z5"

    # 旧值 percent_max 与 karvonen 结果一致：计算基准已统一为 HRR
    legacy_profile = _Profile(hr_zone_model="percent_max", hr_max=190, hr_rest=50)
    assert compute_hr_zones(legacy_profile) == compute_hr_zones(profile)

    # HRmax 不大于 HRrest 时不可计算，并说明原因
    for broken in (_Profile(hr_max=150, hr_rest=150), _Profile(hr_max=140, hr_rest=150)):
        assert can_compute_hr_zones(broken) is False
        assert "大于" in missing_baseline_reason(broken)

    # 同一最大心率、不同静息心率 → 区间随心率储备变化
    assert compute_hr_zones(_Profile(hr_max=190, hr_rest=60))[0]["lower_bpm"] == 125

    # 乳酸阈心率是独立指标，不参与 HRR 区间计算
    with_lthr = _Profile(hr_max=190, hr_rest=50, hr_lthr=170)
    assert compute_hr_zones(with_lthr) == compute_hr_zones(profile)


def test_contract_checker_detects_injected_drift():
    import check_contracts as cc

    base = cc.model_snapshot()
    mutated = {table: {**payload, "columns": dict(payload["columns"])} for table, payload in base.items()}
    mutated["activities"]["columns"]["distance_m"] = {"type": "varchar(64)", "nullable": True}
    errors = cc.diff_snapshots(mutated, base, "模型", "实表")
    assert any("activities.distance_m" in e for e in errors)


def test_contract_files_exist_and_parse():
    import check_contracts as cc

    tables = cc.parse_schema_sql(cc.SCHEMA_SQL)
    assert len(tables) >= 18
    assert {
        "metric_definitions",
        "vendor_metrics",
        "computed_metrics",
        "daily_health",
    } <= set(tables)
    assert "checkpoint" in tables["sync_jobs"].columns
    assert tables["activity_sources"].uniques["uk_src"] == ["user_id", "source_type", "source_record_id"]
    errors, _, ops = cc.check_openapi(cc.OPENAPI_YAML)
    assert errors == [], errors
    assert "/system/health" in ops


def test_model_snapshot_merges_unique_indexes():
    """Index(unique=True) 与 UniqueConstraint 必须归入同一 uniques 口径，避免 MySQL 误报。"""
    import check_contracts as cc

    snapshot = cc.model_snapshot()
    assert snapshot["training_plans"]["uniques"]["ux_tp_version"] == [
        "user_id", "plan_group_key", "version"
    ]


def test_diff_ignores_fk_derived_index_only():
    """InnoDB 外键派生索引不算结构差异，但普通多余索引仍必须报告。"""
    import check_contracts as cc

    left = {"child": {
        "columns": {}, "primary_key": [], "uniques": {},
        "indexes": {}, "foreign_keys": {"fk_child_parent": (["parent_id"], "parent", ["id"])},
    }}
    right = {"child": {
        "columns": {}, "primary_key": [], "uniques": {},
        "indexes": {"fk_child_parent": ["parent_id"]},
        "foreign_keys": {"fk_child_parent": (["parent_id"], "parent", ["id"])},
    }}
    assert cc.diff_snapshots(left, right, "模型", "实表") == []
    right["child"]["indexes"]["ix_extra"] = ["parent_id"]
    errors = cc.diff_snapshots(left, right, "模型", "实表")
    assert any("ix_extra" in error for error in errors)


def test_import_task_contract_matches_response_model():
    """A-01：`GET /data/import/{task}` 的 200 schema 必须与后端 `ImportTaskOut` 逐字段一致。"""
    import typing

    import yaml

    import check_contracts as cc
    from app.schemas.imports import ImportTaskOut

    doc = yaml.safe_load(cc.OPENAPI_YAML.read_text(encoding="utf-8"))
    responses = doc["paths"]["/data/import/{task}"]["get"]["responses"]
    assert "501" not in responses, "任务查询已实现，契约不应再声明 501"
    ref = responses["200"]["content"]["application/json"]["schema"]["$ref"]
    assert ref == "#/components/schemas/ImportTask"

    properties = doc["components"]["schemas"]["ImportTask"]["properties"]
    assert set(properties) == set(ImportTaskOut.model_fields), (
        "契约与 ImportTaskOut 字段不一致: "
        f"仅契约 {sorted(set(properties) - set(ImportTaskOut.model_fields))} / "
        f"仅模型 {sorted(set(ImportTaskOut.model_fields) - set(properties))}"
    )
    for name, model_field in ImportTaskOut.model_fields.items():
        annotation = model_field.annotation
        args = typing.get_args(annotation)
        base = next((arg for arg in args if arg is not type(None)), annotation)
        if base is int:
            expected_type = "integer"
        elif isinstance(base, type) and hasattr(base, "model_fields"):
            # 嵌套对象（如 ImportTaskOut.health）在契约里是 object，不是 string。
            expected_type = "object"
        else:
            expected_type = "string"
        optional = type(None) in args
        declared_nullable = bool(properties[name].get("nullable", False))
        assert properties[name]["type"] == expected_type, f"{name} 类型应为 {expected_type}"
        assert declared_nullable == optional, f"{name}: 契约 nullable={declared_nullable} 与模型不一致"
        if name in ("started_at", "finished_at"):
            assert properties[name]["format"] == "date-time", f"{name} 应为 date-time"


def test_sync_job_contract_covers_pages_and_duration():
    """A-04/Phase 1 遗留：schema.sql 与模型都有的 `pages` / `duration_ms` 必须出现在契约。"""
    import yaml

    import check_contracts as cc

    tables = cc.parse_schema_sql(cc.SCHEMA_SQL)
    for column in ("pages", "duration_ms"):
        assert column in tables["sync_jobs"].columns, f"schema.sql 缺少 sync_jobs.{column}"

    doc = yaml.safe_load(cc.OPENAPI_YAML.read_text(encoding="utf-8"))
    properties = doc["components"]["schemas"]["SyncJob"]["properties"]
    assert properties["pages"]["type"] == "integer"
    assert properties["duration_ms"]["type"] == "integer"
    assert properties["duration_ms"].get("nullable") is True, "duration_ms 在库中可空，契约须标 nullable"
