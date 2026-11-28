"""T03 定向测试：指标层四表 ORM（vendor_metrics / computed_metrics / metric_definitions / daily_health）。

覆盖范围（与 PHASE1_ACCEPTANCE_MATRIX_REVISED.md 对应）：
- A-38 类型差异专项：DECIMAL 精度、JSON 无默认、``CHAR(64)`` 幂等键、``VARCHAR(16)`` 未用枚举、SQLite 侧无 CHECK；
- T05b v2 幂等契约：``idem_key`` / ``idem_key_version`` / ``UNIQUE(user_id, idem_key)`` / ``period_end`` 普通列；
- T12a 兼容：revision→期望表集合未退化（``0002`` 仍 14 张，``0003`` 为 14+4）。

约束：
- 只做离线方言编译 + 隔离内存 SQLite 建表，**不连接正式库**、不读 ``.env``、不发任何 MCP 请求；
- 不依赖 ``conftest`` 的测试库夹具（避免把 Alembic 迁移链引入本任务）。
"""

from __future__ import annotations

from sqlalchemy import create_engine, inspect
from sqlalchemy.dialects import mysql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import CreateTable

import app.models  # noqa: F401  —— 确保四张表注册进 Base.metadata
from app.models.base import Base
from app.models.metric import ComputedMetric, DailyHealth, MetricDefinition, VendorMetric

METRIC_TABLES = ("vendor_metrics", "computed_metrics", "metric_definitions", "daily_health")

# (期望 MySQL 渲染类型, 是否可空)，按蓝图 §3.3 字段顺序逐列锁定。
VENDOR_SPEC: dict[str, tuple[str, bool]] = {
    "id": ("BIGINTUNSIGNED", False),
    "user_id": ("BIGINTUNSIGNED", False),
    "source_type": ("VARCHAR(16)", False),
    "data_source_id": ("BIGINTUNSIGNED", True),
    "metric_code": ("VARCHAR(48)", False),
    "source_metric_name": ("VARCHAR(64)", True),
    "granularity": ("VARCHAR(16)", False),
    "measured_at": ("DATETIME", True),
    "local_date": ("DATE", True),
    "period_start": ("DATETIME", True),
    "period_end": ("DATETIME", True),
    "value_num": ("DECIMAL(14,3)", True),
    "value_text": ("VARCHAR(128)", True),
    "unit": ("VARCHAR(16)", True),
    "algorithm_name": ("VARCHAR(64)", True),
    "algorithm_version": ("VARCHAR(32)", True),
    "raw_ref": ("JSON", True),
    "payload_hash": ("CHAR(64)", True),
    "fetched_at": ("DATETIME", False),
    "idem_key": ("CHAR(64)", False),
    "idem_key_version": ("SMALLINT", False),
}

COMPUTED_SPEC: dict[str, tuple[str, bool]] = {
    "id": ("BIGINTUNSIGNED", False),
    "user_id": ("BIGINTUNSIGNED", False),
    "metric_code": ("VARCHAR(48)", False),
    "granularity": ("VARCHAR(16)", False),
    "activity_id": ("BIGINTUNSIGNED", True),
    "local_date": ("DATE", True),
    "period_start": ("DATETIME", True),
    "period_end": ("DATETIME", True),
    "value_num": ("DECIMAL(14,3)", True),
    "value_text": ("VARCHAR(128)", True),
    "unit": ("VARCHAR(16)", True),
    "algorithm_id": ("BIGINTUNSIGNED", False),
    "params_json": ("JSON", True),
    "input_range": ("JSON", True),
    "coverage": ("DECIMAL(5,2)", True),
    "status": ("VARCHAR(16)", False),
    "computed_at": ("DATETIME", False),
    "idem_key": ("CHAR(64)", False),
    "idem_key_version": ("SMALLINT", False),
}

DEFINITION_SPEC: dict[str, tuple[str, bool]] = {
    "id": ("BIGINTUNSIGNED", False),
    "metric_code": ("VARCHAR(48)", False),
    "name": ("VARCHAR(64)", False),          # M1
    "algorithm_version": ("VARCHAR(32)", False),  # M4
    "formula_ref": ("VARCHAR(128)", True),   # M2
    "inputs_json": ("JSON", True),           # M4
    "unit": ("VARCHAR(16)", True),           # M4
    "status": ("VARCHAR(16)", False),        # M5
    "created_at": ("DATETIME", False),
    "notes": ("TEXT", True),                 # M3
}

DAILY_SPEC: dict[str, tuple[str, bool]] = {
    "id": ("BIGINTUNSIGNED", False),
    "user_id": ("BIGINTUNSIGNED", False),
    "source_type": ("VARCHAR(16)", False),
    "local_date": ("DATE", False),
    "resting_hr": ("SMALLINT", True),
    "hrv_rmssd_ms": ("DECIMAL(6,2)", True),
    "hrv_status": ("VARCHAR(16)", True),        # H8
    "sleep_total_s": ("INTEGER", True),         # H1
    "sleep_score": ("SMALLINT", True),
    "sleep_deep_s": ("INTEGER", True),
    "sleep_shallow_s": ("INTEGER", True),       # H2
    "sleep_rem_s": ("INTEGER", True),
    "sleep_awake_s": ("INTEGER", True),         # H1
    "sleep_efficiency": ("DECIMAL(5,2)", True),  # H3
    "respiration_brpm": ("DECIMAL(4,1)", True),  # H4
    "spo2_pct": ("DECIMAL(4,1)", True),
    "stress_avg": ("SMALLINT", True),
    "training_readiness": ("SMALLINT", True),
    "recovery_time_s": ("INTEGER", True),       # H6
    "source_metric_ref": ("JSON", True),
    "built_from": ("JSON", True),               # H7
    "updated_at": ("DATETIME", False),
}

_SPECS = {
    "vendor_metrics": VENDOR_SPEC,
    "computed_metrics": COMPUTED_SPEC,
    "metric_definitions": DEFINITION_SPEC,
    "daily_health": DAILY_SPEC,
}


def _mysql_type(column) -> str:
    return str(column.type.compile(dialect=mysql.dialect())).replace(" ", "")


def _sqlite_engine():
    """隔离内存库；StaticPool 保证同一连接内建表与插入可见（不落盘、不碰正式库）。"""
    return create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})


def _unique_column_sets(table) -> set[tuple[str, ...]]:
    return {
        tuple(col.name for col in constraint.columns)
        for constraint in table.constraints
        if type(constraint).__name__ == "UniqueConstraint"
    }


# ---------------------------------------------------------------------------
# A. 注册与字段
# ---------------------------------------------------------------------------
def test_metric_tables_registered() -> None:
    for name in METRIC_TABLES:
        assert name in Base.metadata.tables, f"{name} 未注册进 Base.metadata"
    assert len(Base.metadata.tables) >= 18, "业务表口径不少于 14+4=18"
    assert set(Base.metadata.tables) - set(METRIC_TABLES), "原有 14 张表不得消失"


def test_vendor_metrics_schema() -> None:
    table = Base.metadata.tables["vendor_metrics"]
    assert {c.name for c in table.columns} == set(VENDOR_SPEC)
    for name, (expected_type, expected_nullable) in VENDOR_SPEC.items():
        col = table.columns[name]
        assert _mysql_type(col) == expected_type, f"vendor_metrics.{name} 类型渲染不符"
        assert col.nullable is expected_nullable, f"vendor_metrics.{name} 可空性不符"


def test_computed_metrics_schema() -> None:
    table = Base.metadata.tables["computed_metrics"]
    assert {c.name for c in table.columns} == set(COMPUTED_SPEC)
    for name, (expected_type, expected_nullable) in COMPUTED_SPEC.items():
        col = table.columns[name]
        assert _mysql_type(col) == expected_type, f"computed_metrics.{name} 类型渲染不符"
        assert col.nullable is expected_nullable, f"computed_metrics.{name} 可空性不符"


def test_metric_definitions_schema() -> None:
    table = Base.metadata.tables["metric_definitions"]
    assert {c.name for c in table.columns} == set(DEFINITION_SPEC)
    for name, (expected_type, expected_nullable) in DEFINITION_SPEC.items():
        col = table.columns[name]
        assert _mysql_type(col) == expected_type, f"metric_definitions.{name} 类型渲染不符"
        assert col.nullable is expected_nullable, f"metric_definitions.{name} 可空性不符"
    status = table.columns["status"]
    assert status.server_default is not None and str(status.server_default.arg) == "'active'", "M5 默认值必须为 active"


def test_daily_health_schema() -> None:
    table = Base.metadata.tables["daily_health"]
    assert {c.name for c in table.columns} == set(DAILY_SPEC)
    for name, (expected_type, expected_nullable) in DAILY_SPEC.items():
        col = table.columns[name]
        assert _mysql_type(col) == expected_type, f"daily_health.{name} 类型渲染不符"
        assert col.nullable is expected_nullable, f"daily_health.{name} 可空性不符"


def test_daily_health_excludes_body_battery_and_vo2max() -> None:
    """H5：不建 Body Battery 标准字段；D-07-04：VO₂max 不进 daily_health。"""
    columns = {c.name for c in Base.metadata.tables["daily_health"].columns}
    assert not [c for c in columns if c.startswith("body_battery")], "H5 禁止 Body Battery 落 daily_health"
    assert "vo2max" not in columns, "VO₂max 不得进 daily_health（D-07-04）"


# ---------------------------------------------------------------------------
# B. T05b v2 幂等契约
# ---------------------------------------------------------------------------
def test_idem_key_contract_two_fact_tables() -> None:
    for name in ("vendor_metrics", "computed_metrics"):
        table = Base.metadata.tables[name]
        idem = table.columns["idem_key"]
        assert _mysql_type(idem) == "CHAR(64)"
        assert idem.nullable is False
        version = table.columns["idem_key_version"]
        assert _mysql_type(version) == "SMALLINT"
        assert version.nullable is False
        assert version.server_default is not None and str(version.server_default.arg) == "1"
        assert ("user_id", "idem_key") in _unique_column_sets(table), f"{name} 唯一键必须为 (user_id, idem_key)"
        assert _unique_column_sets(table) == {("user_id", "idem_key")}, f"{name} 不得出现其它唯一键"


def test_period_end_is_plain_nullable_datetime() -> None:
    for name in ("vendor_metrics", "computed_metrics"):
        col = Base.metadata.tables[name].columns["period_end"]
        assert _mysql_type(col) == "DATETIME"
        assert col.nullable is True
        assert col.computed is None, "D-6：period_end 不得是生成列"
        assert col.server_default is None, "period_end 不得带默认值"


def test_no_generated_columns_anywhere() -> None:
    for name in METRIC_TABLES:
        table = Base.metadata.tables[name]
        assert [c.name for c in table.columns if c.computed is not None] == [], f"{name} 出现生成列"
        assert [c.name for c in table.columns if c.identity is not None] == [], f"{name} 出现 identity 列"


# ---------------------------------------------------------------------------
# C. 类型差异专项（A-38）
# ---------------------------------------------------------------------------
def test_no_enum_type_and_no_check_constraint() -> None:
    for name in METRIC_TABLES:
        table = Base.metadata.tables[name]
        for col in table.columns:
            assert type(col.type).__name__ != "ENUM", f"{name}.{col.name} 不得使用数据库枚举"
        checks = [c for c in table.constraints if type(c).__name__ == "CheckConstraint"]
        # D-1 之后：两条事实表各自必须带且只带一条选择器 CHECK（渲染名与表达式均与契约一致）；
        # 其余指标表仍不得带任何 CHECK（A-38 的“零 CHECK”只对非事实表成立）。
        expected_checks = {
            "vendor_metrics": {
                (
                    "ck_vendor_metrics_ck_vendor_selector",
                    "measured_at IS NOT NULL OR local_date IS NOT NULL OR period_start IS NOT NULL",
                ),
            },
            "computed_metrics": {
                (
                    "ck_computed_metrics_ck_computed_selector",
                    "activity_id IS NOT NULL OR local_date IS NOT NULL OR period_start IS NOT NULL",
                ),
            },
        }.get(name, set())
        got_checks = sorted((str(c.name), " ".join(str(c.sqltext).split())) for c in checks)
        assert got_checks == sorted(expected_checks), (
            f"{name} CHECK 约束集合不符：期望 {sorted(expected_checks)}，实测 {got_checks}"
        )
        ddl = str(CreateTable(table).compile(dialect=mysql.dialect()))
        assert "ENUM" not in ddl.upper(), f"{name} MySQL DDL 出现 ENUM"


def test_json_columns_have_no_default() -> None:
    for name in METRIC_TABLES:
        table = Base.metadata.tables[name]
        for col in table.columns:
            if _mysql_type(col) == "JSON":
                assert col.server_default is None, f"{name}.{col.name} JSON 列不得设 DEFAULT"


def test_char64_idem_index_length_is_legal() -> None:
    """utf8mb4 下 CHAR(64)+BIGINT 唯一键 = 64*4+8 = 264 字节，远低于 3072 上限。"""
    table = Base.metadata.tables["vendor_metrics"]
    worst = 64 * 4 + 8
    assert worst < 3072
    assert table.columns["idem_key"].type.length == 64


# ---------------------------------------------------------------------------
# D. 外键与级联
# ---------------------------------------------------------------------------
def test_foreign_keys_and_delete_rules() -> None:
    expected = {
        "vendor_metrics": {("user_id", "users.id", "CASCADE"), ("data_source_id", "data_sources.id", "SET NULL")},
        "computed_metrics": {
            ("user_id", "users.id", "CASCADE"),
            ("activity_id", "activities.id", "CASCADE"),
            ("algorithm_id", "metric_definitions.id", "RESTRICT"),
        },
        "daily_health": {("user_id", "users.id", "CASCADE")},
        "metric_definitions": set(),
    }
    for name, want in expected.items():
        table = Base.metadata.tables[name]
        got = {(fk.parent.name, fk.target_fullname, fk.ondelete) for fk in table.foreign_keys}
        assert got == want, f"{name} 外键/删除规则不符：{got}"


# ---------------------------------------------------------------------------
# E. 隔离 SQLite 建表与约束实测（内存库，不落盘）
# ---------------------------------------------------------------------------
def test_sqlite_create_all_and_idem_uniqueness() -> None:
    from datetime import date, datetime

    engine = _sqlite_engine()

    def vendor_row(key: str, metric_code: str) -> dict:
        return {
            "user_id": 1,
            "source_type": "garmin_mcp",
            "metric_code": metric_code,
            "granularity": "daily",
            "fetched_at": datetime(2026, 11, 21),
            "local_date": date(2026, 11, 21),
            "idem_key": key,
        }

    try:
        Base.metadata.create_all(engine, tables=[Base.metadata.tables[n] for n in METRIC_TABLES])
        inspector = inspect(engine)
        assert set(inspector.get_table_names()) == set(METRIC_TABLES)

        with engine.begin() as conn:
            conn.execute(VendorMetric.__table__.insert(), [vendor_row("a" * 64, "hrv.nightly_rmssd")])
            conn.execute(VendorMetric.__table__.insert(), [vendor_row("b" * 64, "training_status")])

        with engine.begin() as conn:
            try:
                conn.execute(VendorMetric.__table__.insert(), [vendor_row("a" * 64, "training_status")])
            except IntegrityError:
                pass
            else:  # pragma: no cover - 约束失效才会走到
                raise AssertionError("同一 (user_id, idem_key) 必须被 UNIQUE 拒绝")

        with engine.connect() as conn:
            rows = conn.execute(VendorMetric.__table__.select()).fetchall()
        assert len(rows) == 2
        assert {r.idem_key for r in rows} == {"a" * 64, "b" * 64}
    finally:
        engine.dispose()


def test_sqlite_metric_definitions_and_daily_health_uniqueness() -> None:
    from datetime import date, datetime

    engine = _sqlite_engine()
    try:
        Base.metadata.create_all(engine, tables=[Base.metadata.tables[n] for n in METRIC_TABLES])
        with engine.begin() as conn:
            conn.execute(
                MetricDefinition.__table__.insert(),
                [{"metric_code": "load.trimp", "name": "TRIMP", "algorithm_version": "v1",
                  "created_at": datetime(2026, 11, 21)}],
            )
            conn.execute(
                DailyHealth.__table__.insert(),
                [{"user_id": 1, "source_type": "garmin_mcp", "local_date": date(2026, 11, 20),
                  "updated_at": datetime(2026, 11, 21)}],
            )
            conn.execute(
                DailyHealth.__table__.insert(),
                [{"user_id": 1, "source_type": "coros_mcp", "local_date": date(2026, 11, 20),
                  "updated_at": datetime(2026, 11, 21)}],
            )

        for table, payload, label in (
            (MetricDefinition.__table__,
             {"metric_code": "load.trimp", "name": "TRIMP", "algorithm_version": "v1",
              "created_at": datetime(2026, 11, 21)}, "uk_metric_def(metric_code, algorithm_version)"),
            (DailyHealth.__table__,
             {"user_id": 1, "source_type": "garmin_mcp", "local_date": date(2026, 11, 20),
              "updated_at": datetime(2026, 11, 21)}, "uk_daily(user_id, source_type, local_date)"),
        ):
            with engine.begin() as conn:
                try:
                    conn.execute(table.insert(), [payload])
                except IntegrityError:
                    pass
                else:  # pragma: no cover
                    raise AssertionError(f"{label} 未生效")

        with engine.connect() as conn:
            assert len(conn.execute(DailyHealth.__table__.select()).fetchall()) == 2, "两厂商同日必须允许并存"
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# F. T12a 兼容（不得把 0002 的 14 张表改成 18 张）
# ---------------------------------------------------------------------------
def test_t12a_revision_aware_expectations_unchanged() -> None:
    from app.core.sqlite_guard import BUSINESS_TABLES, EXPECTED_TABLES_BY_REVISION

    assert len(BUSINESS_TABLES) == 14
    by_rev = EXPECTED_TABLES_BY_REVISION
    assert by_rev["0002_file_user_fk"] == BUSINESS_TABLES, "0002 期望集合必须仍是 14 张"
    assert by_rev["0003_phase1_core_schema"] == BUSINESS_TABLES | set(METRIC_TABLES), "0003 期望集合必须为 14+4"
    assert set(METRIC_TABLES) - by_rev["0002_file_user_fk"] == set(METRIC_TABLES), "四张指标表不得出现在 0002"
