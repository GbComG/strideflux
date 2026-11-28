"""Phase 1 core schema：Δ-01/Δ-02 扩展列 + 指标层四表 + 历史回填 + SQLite 主来源部分唯一索引。

范围（T04-2，与 `docs/architecture/FINAL_PRODUCT_BLUEPRINT/DATA_MODEL_DESIGN.md` §3.1/3.2/3.3、
`evidence/phase1/T05B_IDEM_KEY_CONTRACT_V2.md` §7 对齐）：
- `activities` 补 `display_source` / `merge_status`；
- `activity_sources` 补 `match_confidence` / `match_method` / `is_primary` / `match_status`；
- 新建 `vendor_metrics` / `computed_metrics` / `metric_definitions` / `daily_health`；
- 历史回填：每活动选 1 条主来源（`manual` > `garmin_mcp` > `coros_mcp`，同级取 `MIN(id)`），
  `display_source` 由主来源派生，`merge_status='single'`；纯 SQL，无窗口函数，可重复执行；
- `uk_activity_primary` 为 **仅 SQLite 存在** 的部分唯一索引（`WHERE is_primary = 1`），
  MySQL 侧不建（继续由应用层 + 一致性校验任务保证）。

Revision ID: 0003_phase1_core_schema
Revises: 0002_file_user_fk
Create Date: 2026-11-21
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# --- 迁移内联的便携类型（与初始迁移同模式：MySQL 原生，SQLite 变体）---
from sqlalchemy import Integer, SmallInteger, Text
from sqlalchemy.dialects import mysql
from sqlalchemy.dialects import mysql as _mysql

BIGINT_U = _mysql.BIGINT(unsigned=True).with_variant(Integer, "sqlite")
TINY01 = _mysql.TINYINT(display_width=1).with_variant(SmallInteger, "sqlite")
# --- 内联类型结束 ---

revision: str = "0003_phase1_core_schema"
down_revision: str | None = "0002_file_user_fk"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PRIMARY_INDEX = "uk_activity_primary"

#: 回填优先级：manual 最高，garmin_mcp 次之，coros_mcp 最低；未识别取值排最后。
_PRIORITY_CASE = (
    "CASE source_type "
    "WHEN 'manual' THEN 0 "
    "WHEN 'garmin_mcp' THEN 1 "
    "WHEN 'coros_mcp' THEN 2 "
    "ELSE 3 END"
)


def _is_sqlite() -> bool:
    return op.get_bind().dialect.name == "sqlite"


def upgrade() -> None:
    # ---- 1. 既有表补 6 列（SQLite 走 batch 重建；MySQL 同 API 生成普通 ALTER TABLE ADD COLUMN）----
    with op.batch_alter_table("activities") as batch_op:
        batch_op.add_column(
            sa.Column("display_source", mysql.VARCHAR(length=16), nullable=True,
                      comment="由主来源派生的展示来源；唯一真相在 activity_sources.is_primary")
        )
        batch_op.add_column(
            sa.Column("merge_status", mysql.VARCHAR(length=16), nullable=False,
                      server_default=sa.text("'single'"),
                      comment="single/linked/conflict")
        )

    with op.batch_alter_table("activity_sources") as batch_op:
        batch_op.add_column(
            sa.Column("match_confidence", mysql.DECIMAL(precision=3, scale=2), nullable=True,
                      comment="跨源匹配置信度（0–1）；同源恒 NULL")
        )
        batch_op.add_column(
            sa.Column("match_method", mysql.VARCHAR(length=16), nullable=True,
                      comment="fingerprint/time_distance/manual")
        )
        batch_op.add_column(
            sa.Column("is_primary", TINY01, nullable=False, server_default=sa.text("0"),
                      comment="每活动至多 1 条主来源；唯一性由部分唯一索引兜底")
        )
        batch_op.add_column(
            sa.Column("match_status", mysql.VARCHAR(length=16), nullable=False,
                      server_default=sa.text("'single'"),
                      comment="single/auto/confirmed/rejected/ambiguous")
        )

    # ---- 2. 指标层四表（DDL 与 app/models/metric.py 声明逐字等价）----
    # 先建被引用的 metric_definitions（computed_metrics.algorithm_id RESTRICT 指向它）。
    op.create_table(
        "metric_definitions",
        sa.Column("id", BIGINT_U, autoincrement=True, nullable=False),
        sa.Column("metric_code", mysql.VARCHAR(length=48), nullable=False),
        sa.Column("name", mysql.VARCHAR(length=64), nullable=False, comment="M1：展示名，NOT NULL"),
        sa.Column("algorithm_version", mysql.VARCHAR(length=32), nullable=False,
                  comment="M4：与 metric_code 组成唯一键"),
        sa.Column("formula_ref", mysql.VARCHAR(length=128), nullable=True,
                  comment="M2：公式文档锚点，如 docs/02 §9"),
        sa.Column("inputs_json", mysql.JSON(), nullable=True,
                  comment="M4：输入声明；MySQL JSON 列不设 DEFAULT"),
        sa.Column("unit", mysql.VARCHAR(length=16), nullable=True, comment="M4：口径单位，可空"),
        sa.Column("status", mysql.VARCHAR(length=16), nullable=False,
                  server_default=sa.text("'active'")),
        sa.Column("created_at", mysql.DATETIME(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("notes", Text, nullable=True, comment="M3：自由备注"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_metric_definitions")),
        sa.UniqueConstraint("metric_code", "algorithm_version", name="uk_metric_def"),
        comment="指标定义与算法版本注册表；deprecated 只标记不删除",
    )

    op.create_table(
        "vendor_metrics",
        sa.Column("id", BIGINT_U, autoincrement=True, nullable=False),
        sa.Column("user_id", BIGINT_U, nullable=False),
        sa.Column("source_type", mysql.VARCHAR(length=16), nullable=False,
                  comment="garmin_mcp/coros_mcp，取值校验在 Service 层，不用数据库枚举"),
        sa.Column("data_source_id", BIGINT_U, nullable=True,
                  comment="具体实例（多账号/多部署时可区分）"),
        sa.Column("metric_code", mysql.VARCHAR(length=48), nullable=False,
                  comment="标准化标识，如 hrv.nightly_rmssd"),
        sa.Column("source_metric_name", mysql.VARCHAR(length=64), nullable=True, comment="厂商原名"),
        sa.Column("granularity", mysql.VARCHAR(length=16), nullable=False,
                  comment="instant/daily/period/series；series 语义仍未定义（T05b v2 §9）"),
        sa.Column("measured_at", mysql.DATETIME(), nullable=True, comment="UTC，秒精度"),
        sa.Column("local_date", mysql.DATE(), nullable=True, comment="归属本地日期"),
        sa.Column("period_start", mysql.DATETIME(), nullable=True),
        sa.Column("period_end", mysql.DATETIME(), nullable=True,
                  comment="D-6：普通可空 DATETIME，参与身份字段，不是生成列"),
        sa.Column("value_num", mysql.DECIMAL(precision=14, scale=3), nullable=True),
        sa.Column("value_text", mysql.VARCHAR(length=128), nullable=True, comment="枚举/状态文本"),
        sa.Column("unit", mysql.VARCHAR(length=16), nullable=True,
                  comment="ms、score、s、bpm、pct 等"),
        sa.Column("algorithm_name", mysql.VARCHAR(length=64), nullable=True, comment="厂商算法名"),
        sa.Column("algorithm_version", mysql.VARCHAR(length=32), nullable=True,
                  comment="取不到即 NULL，禁止伪造"),
        sa.Column("raw_ref", mysql.JSON(), nullable=True,
                  comment="精简引用（工具名 + 记录键 + raw_sha256），不存整包原文"),
        sa.Column("payload_hash", mysql.CHAR(length=64), nullable=True, comment="幂等/变更判定"),
        sa.Column("fetched_at", mysql.DATETIME(), nullable=False,
                  comment="抓取时间，由写入路径显式赋值"),
        sa.Column("idem_key", mysql.CHAR(length=64), nullable=False,
                  comment="T05b v2：SHA-256 小写十六进制，身份字段 8 项顺序见契约 §2"),
        sa.Column("idem_key_version", mysql.SMALLINT(), nullable=False,
                  server_default=sa.text("1")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vendor_metrics")),
        sa.UniqueConstraint("user_id", "idem_key", name="uk_vendor_metric_idem"),
        sa.CheckConstraint(
            "measured_at IS NOT NULL OR local_date IS NOT NULL OR period_start IS NOT NULL",
            name="ck_vendor_selector",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_vm_user", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["data_source_id"], ["data_sources.id"], name="fk_vm_ds",
                                ondelete="SET NULL"),
        comment="厂商原生指标（长表）；任何聚合必须 GROUP BY source_type",
    )
    op.create_index("idx_vm_user_code_time", "vendor_metrics",
                    ["user_id", "metric_code", "measured_at"], unique=False)
    op.create_index("idx_vm_user_source_date", "vendor_metrics",
                    ["user_id", "source_type", "local_date"], unique=False)

    op.create_table(
        "computed_metrics",
        sa.Column("id", BIGINT_U, autoincrement=True, nullable=False),
        sa.Column("user_id", BIGINT_U, nullable=False),
        sa.Column("metric_code", mysql.VARCHAR(length=48), nullable=False),
        sa.Column("granularity", mysql.VARCHAR(length=16), nullable=False,
                  comment="activity/daily/period"),
        sa.Column("activity_id", BIGINT_U, nullable=True,
                  comment="D-7：仅物理 DELETE 触发 CASCADE，软删/恢复不影响本行"),
        sa.Column("local_date", mysql.DATE(), nullable=True),
        sa.Column("period_start", mysql.DATETIME(), nullable=True),
        sa.Column("period_end", mysql.DATETIME(), nullable=True,
                  comment="D-6：普通可空 DATETIME，参与身份字段，不是生成列"),
        sa.Column("value_num", mysql.DECIMAL(precision=14, scale=3), nullable=True),
        sa.Column("value_text", mysql.VARCHAR(length=128), nullable=True),
        sa.Column("unit", mysql.VARCHAR(length=16), nullable=True),
        sa.Column("algorithm_id", BIGINT_U, nullable=False,
                  comment="必须指向已注册算法；deprecated 定义不删除，故用 RESTRICT"),
        sa.Column("params_json", mysql.JSON(), nullable=True, comment="计算参数快照，如 k/hr_max"),
        sa.Column("input_range", mysql.JSON(), nullable=True, comment="输入范围：活动数/时间窗/来源集合"),
        sa.Column("coverage", mysql.DECIMAL(precision=5, scale=2), nullable=True, comment="数据覆盖率"),
        sa.Column("status", mysql.VARCHAR(length=16), nullable=False,
                  comment="ok/insufficient_data/stale；取值校验在 Service 层"),
        sa.Column("computed_at", mysql.DATETIME(), nullable=False,
                  comment="计算时间，由写入路径显式赋值"),
        sa.Column("idem_key", mysql.CHAR(length=64), nullable=False,
                  comment="T05b v2：身份字段 8 项顺序见契约 §3（含 activity_id/algorithm_id）"),
        sa.Column("idem_key_version", mysql.SMALLINT(), nullable=False,
                  server_default=sa.text("1")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_computed_metrics")),
        sa.UniqueConstraint("user_id", "idem_key", name="uk_computed_metric_idem"),
        sa.CheckConstraint(
            "activity_id IS NOT NULL OR local_date IS NOT NULL OR period_start IS NOT NULL",
            name="ck_computed_selector",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_cm_user", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["activity_id"], ["activities.id"], name="fk_cm_activity",
                                ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["algorithm_id"], ["metric_definitions.id"], name="fk_cm_algorithm",
                                ondelete="RESTRICT"),
        comment="自算指标；算法版本升级→新 algorithm_id 行并存，旧行保留",
    )

    op.create_table(
        "daily_health",
        sa.Column("id", BIGINT_U, autoincrement=True, nullable=False),
        sa.Column("user_id", BIGINT_U, nullable=False),
        sa.Column("source_type", mysql.VARCHAR(length=16), nullable=False,
                  comment="按来源隔离，禁止跨源合并"),
        sa.Column("local_date", mysql.DATE(), nullable=False, comment="身份字段，NOT NULL"),
        sa.Column("resting_hr", mysql.SMALLINT(), nullable=True),
        sa.Column("hrv_rmssd_ms", mysql.DECIMAL(precision=6, scale=2), nullable=True),
        sa.Column("hrv_status", mysql.VARCHAR(length=16), nullable=True,
                  comment="H8：Garmin 四态 balanced/unbalanced/low/no_status；COROS 不映射到 Garmin 四态"),
        sa.Column("sleep_total_s", mysql.INTEGER(), nullable=True,
                  comment="H1：仅主睡眠实际睡眠时长，不含清醒、不含小睡"),
        sa.Column("sleep_score", mysql.SMALLINT(), nullable=True),
        sa.Column("sleep_deep_s", mysql.INTEGER(), nullable=True),
        sa.Column("sleep_shallow_s", mysql.INTEGER(), nullable=True, comment="H2：浅睡命名采用 sleep_shallow_s"),
        sa.Column("sleep_rem_s", mysql.INTEGER(), nullable=True),
        sa.Column("sleep_awake_s", mysql.INTEGER(), nullable=True, comment="H1：清醒时间独立字段"),
        sa.Column("sleep_efficiency", mysql.DECIMAL(precision=5, scale=2), nullable=True,
                  comment="H3：只存厂商直供可靠值，Phase 1 不自算"),
        sa.Column("respiration_brpm", mysql.DECIMAL(precision=4, scale=1), nullable=True,
                  comment="H4：单位 次/分钟"),
        sa.Column("spo2_pct", mysql.DECIMAL(precision=4, scale=1), nullable=True),
        sa.Column("stress_avg", mysql.SMALLINT(), nullable=True),
        sa.Column("training_readiness", mysql.SMALLINT(), nullable=True),
        sa.Column("recovery_time_s", mysql.INTEGER(), nullable=True,
                  comment="H6：库内秒，前端转小时；Garmin 小时由适配器换算，COROS 单位未验证前不写入"),
        sa.Column("source_metric_ref", mysql.JSON(), nullable=True,
                  comment="来源指标引用（精简，不含整包原文）"),
        sa.Column("built_from", mysql.JSON(), nullable=True, comment="H7：构建来源版本戳；内部结构留 T09"),
        # D-6：仅 DEFAULT CURRENT_TIMESTAMP，不套 on_update；onupdate 是 ORM 层行为，不产 DDL。
        sa.Column("updated_at", mysql.DATETIME(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_daily_health")),
        sa.UniqueConstraint("user_id", "source_type", "local_date", name="uk_daily"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_dh_user", ondelete="CASCADE"),
        comment="日粒度健康读优化投影，可由 vendor_metrics 重建",
    )

    # ---- 3. 历史回填（纯 SQL；GROUP BY + MIN(id)，无窗口函数；重复执行结果不变）----
    # 3.1 先全部复位，保证回填幂等（重复执行不会残留上一轮的主来源标记）。
    op.execute("UPDATE activity_sources SET is_primary = 0")

    # 3.2 每活动选 1 条主来源：优先级 manual > garmin_mcp > coros_mcp，同级取 MIN(id)。
    op.execute(
        f"""
        UPDATE activity_sources
        SET is_primary = 1
        WHERE id IN (
            SELECT primary_id
            FROM (
                SELECT g.activity_id, g.primary_id
                FROM (
                    SELECT activity_id,
                           {_PRIORITY_CASE} AS prio,
                           MIN(id) AS primary_id
                    FROM activity_sources
                    GROUP BY activity_id, prio
                ) AS g
                JOIN (
                    SELECT activity_id,
                           MIN({_PRIORITY_CASE}) AS min_prio
                    FROM activity_sources
                    GROUP BY activity_id
                ) AS m
                  ON m.activity_id = g.activity_id AND g.prio = m.min_prio
            ) AS picked
        )
        """
    )

    # 3.3 display_source 由主来源派生；无来源的活动保持 NULL。
    op.execute(
        """
        UPDATE activities
        SET display_source = (
            SELECT s.source_type
            FROM activity_sources AS s
            WHERE s.activity_id = activities.id AND s.is_primary = 1
        )
        WHERE EXISTS (
            SELECT 1
            FROM activity_sources AS s
            WHERE s.activity_id = activities.id AND s.is_primary = 1
        )
        """
    )

    # 3.4 历史行统一置 single（加列默认值已是 'single'，此处显式复位，保持回填口径一致）。
    op.execute("UPDATE activities SET merge_status = 'single'")

    # ---- 4. 仅 SQLite：同一活动至多一条主来源的部分唯一索引；MySQL 不建 ----
    if _is_sqlite():
        op.create_index(
            _PRIMARY_INDEX,
            "activity_sources",
            ["activity_id"],
            unique=True,
            sqlite_where=sa.text("is_primary = 1"),
        )


def downgrade() -> None:
    # 逆序回滚：先删 SQLite 部分唯一索引，再删四表，最后移除 6 列；0002 既有语义（含 uk_job_running）不动。
    if _is_sqlite():
        op.drop_index(_PRIMARY_INDEX, table_name="activity_sources")

    op.drop_table("daily_health")
    op.drop_table("computed_metrics")
    op.drop_table("vendor_metrics")
    op.drop_table("metric_definitions")

    with op.batch_alter_table("activity_sources") as batch_op:
        batch_op.drop_column("match_confidence")
        batch_op.drop_column("match_method")
        batch_op.drop_column("is_primary")
        batch_op.drop_column("match_status")

    with op.batch_alter_table("activities") as batch_op:
        batch_op.drop_column("display_source")
        batch_op.drop_column("merge_status")
