"""指标层四张核心表：厂商指标、自算指标、算法注册、每日健康投影（Phase 1 / T03）。

依据（只读、不重新设计）：
- ``docs/architecture/FINAL_PRODUCT_BLUEPRINT/DATA_MODEL_DESIGN.md`` §3.3（行 58-119）——字段与唯一键的唯一事实源；
- ``evidence/phase1/T05B_IDEM_KEY_CONTRACT_V2.md``（方案 B / v2，冻结）——两张指标事实表的幂等键形态、
  身份字段顺序与 ``period_end`` 归属；本文件按该契约实现 ``idem_key`` / ``idem_key_version`` /
  ``UNIQUE(user_id, idem_key)``，**不实现蓝图原 ``COALESCE`` 生成列方案**（v2 明令禁止生成列）；
- 负责人已签认的字段决策 M1–M5（``metric_definitions``）与 H1–H9（``daily_health``）。

边界：
- 本文件**只做 ORM 映射**，不含任何迁移（``0003_phase1_core_schema`` 归 T04）；
- 不新增蓝图以外的业务字段，不改单位，不合并厂商与自算语义；
- 不在数据库层使用 ``ENUM``（``source_type`` / ``granularity`` / ``status`` 均为 ``VARCHAR``，
  取值合法性由 Service 层保证）；
- 不建生成列、不加 ``period_end > period_start`` 之类未经批准的约束。
"""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import CheckConstraint, ForeignKey, Index, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.mysql import CHAR, DATETIME, DATE, DECIMAL, INTEGER, JSON, SMALLINT, VARCHAR
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.types import BIGINT_U

_TS_CREATED = text("CURRENT_TIMESTAMP")

#: 幂等键口径（T05b v2 §1）：CHAR(64) 小写十六进制 + 版本列，唯一性只由数据库约束保证。
_IDEM_LEN = 64


class VendorMetric(Base):
    """厂商提供的标准化指标（长表；Garmin 与 COROS 同概念也是两行）。"""

    __tablename__ = "vendor_metrics"
    __table_args__ = (
        UniqueConstraint("user_id", "idem_key", name="uk_vendor_metric_idem"),
        Index("idx_vm_user_code_time", "user_id", "metric_code", "measured_at"),
        Index("idx_vm_user_source_date", "user_id", "source_type", "local_date"),
        CheckConstraint(
            "measured_at IS NOT NULL OR local_date IS NOT NULL OR period_start IS NOT NULL",
            name="ck_vendor_selector",
        ),
        {"comment": "厂商原生指标（长表）；任何聚合必须 GROUP BY source_type"},
    )

    id: Mapped[int] = mapped_column(BIGINT_U, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BIGINT_U, ForeignKey("users.id", ondelete="CASCADE", name="fk_vm_user"), nullable=False
    )
    source_type: Mapped[str] = mapped_column(
        VARCHAR(16), nullable=False, comment="garmin_mcp/coros_mcp，取值校验在 Service 层，不用数据库枚举"
    )
    data_source_id: Mapped[int | None] = mapped_column(
        BIGINT_U, ForeignKey("data_sources.id", ondelete="SET NULL", name="fk_vm_ds"), nullable=True,
        comment="具体实例（多账号/多部署时可区分）",
    )
    metric_code: Mapped[str] = mapped_column(VARCHAR(48), nullable=False, comment="标准化标识，如 hrv.nightly_rmssd")
    source_metric_name: Mapped[str | None] = mapped_column(VARCHAR(64), nullable=True, comment="厂商原名")
    granularity: Mapped[str] = mapped_column(
        VARCHAR(16), nullable=False, comment="instant/daily/period/series；series 语义仍未定义（T05b v2 §9）"
    )
    measured_at: Mapped[datetime | None] = mapped_column(DATETIME, nullable=True, comment="UTC，秒精度")
    local_date: Mapped[date | None] = mapped_column(DATE, nullable=True, comment="归属本地日期")
    period_start: Mapped[datetime | None] = mapped_column(DATETIME, nullable=True)
    period_end: Mapped[datetime | None] = mapped_column(
        DATETIME, nullable=True, comment="D-6：普通可空 DATETIME，参与身份字段，不是生成列"
    )
    value_num: Mapped[float | None] = mapped_column(DECIMAL(14, 3), nullable=True)
    value_text: Mapped[str | None] = mapped_column(VARCHAR(128), nullable=True, comment="枚举/状态文本")
    unit: Mapped[str | None] = mapped_column(VARCHAR(16), nullable=True, comment="ms、score、s、bpm、pct 等")
    algorithm_name: Mapped[str | None] = mapped_column(VARCHAR(64), nullable=True, comment="厂商算法名")
    algorithm_version: Mapped[str | None] = mapped_column(
        VARCHAR(32), nullable=True, comment="取不到即 NULL，禁止伪造"
    )
    raw_ref: Mapped[dict | None] = mapped_column(
        JSON, nullable=True, comment="精简引用（工具名 + 记录键 + raw_sha256），不存整包原文"
    )
    payload_hash: Mapped[str | None] = mapped_column(CHAR(64), nullable=True, comment="幂等/变更判定")
    fetched_at: Mapped[datetime] = mapped_column(DATETIME, nullable=False, comment="抓取时间，由写入路径显式赋值")
    idem_key: Mapped[str] = mapped_column(
        CHAR(_IDEM_LEN), nullable=False, comment="T05b v2：SHA-256 小写十六进制，身份字段 8 项顺序见契约 §2"
    )
    idem_key_version: Mapped[int] = mapped_column(
        SMALLINT, nullable=False, server_default=text("1")
    )


class ComputedMetric(Base):
    """RunnerData 自主计算的指标；每条必须挂到已注册算法。"""

    __tablename__ = "computed_metrics"
    __table_args__ = (
        UniqueConstraint("user_id", "idem_key", name="uk_computed_metric_idem"),
        CheckConstraint(
            "activity_id IS NOT NULL OR local_date IS NOT NULL OR period_start IS NOT NULL",
            name="ck_computed_selector",
        ),
        {"comment": "自算指标；算法版本升级→新 algorithm_id 行并存，旧行保留"},
    )

    id: Mapped[int] = mapped_column(BIGINT_U, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BIGINT_U, ForeignKey("users.id", ondelete="CASCADE", name="fk_cm_user"), nullable=False
    )
    metric_code: Mapped[str] = mapped_column(VARCHAR(48), nullable=False)
    granularity: Mapped[str] = mapped_column(
        VARCHAR(16), nullable=False, comment="activity/daily/period"
    )
    activity_id: Mapped[int | None] = mapped_column(
        BIGINT_U,
        ForeignKey("activities.id", ondelete="CASCADE", name="fk_cm_activity"),
        nullable=True,
        comment="D-7：仅物理 DELETE 触发 CASCADE，软删/恢复不影响本行",
    )
    local_date: Mapped[date | None] = mapped_column(DATE, nullable=True)
    period_start: Mapped[datetime | None] = mapped_column(DATETIME, nullable=True)
    period_end: Mapped[datetime | None] = mapped_column(
        DATETIME, nullable=True, comment="D-6：普通可空 DATETIME，参与身份字段，不是生成列"
    )
    value_num: Mapped[float | None] = mapped_column(DECIMAL(14, 3), nullable=True)
    value_text: Mapped[str | None] = mapped_column(VARCHAR(128), nullable=True)
    unit: Mapped[str | None] = mapped_column(VARCHAR(16), nullable=True)
    algorithm_id: Mapped[int] = mapped_column(
        BIGINT_U,
        ForeignKey("metric_definitions.id", ondelete="RESTRICT", name="fk_cm_algorithm"),
        nullable=False,
        comment="必须指向已注册算法；deprecated 定义不删除，故用 RESTRICT",
    )
    params_json: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="计算参数快照，如 k/hr_max")
    input_range: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="输入范围：活动数/时间窗/来源集合")
    coverage: Mapped[float | None] = mapped_column(DECIMAL(5, 2), nullable=True, comment="数据覆盖率")
    status: Mapped[str] = mapped_column(
        VARCHAR(16), nullable=False, comment="ok/insufficient_data/stale；取值校验在 Service 层"
    )
    computed_at: Mapped[datetime] = mapped_column(DATETIME, nullable=False, comment="计算时间，由写入路径显式赋值")
    idem_key: Mapped[str] = mapped_column(
        CHAR(_IDEM_LEN), nullable=False, comment="T05b v2：身份字段 8 项顺序见契约 §3（含 activity_id/algorithm_id）"
    )
    idem_key_version: Mapped[int] = mapped_column(
        SMALLINT, nullable=False, server_default=text("1")
    )


class MetricDefinition(Base):
    """算法注册表：让“这个数字怎么来的”可查（M1–M5 已签认）。

    M5：``status`` 仅 ``active`` / ``deprecated``，用 ``VARCHAR(16)`` 而非数据库枚举；
    ``deprecated`` 只标记、不删除历史算法定义。
    """

    __tablename__ = "metric_definitions"
    __table_args__ = (
        UniqueConstraint("metric_code", "algorithm_version", name="uk_metric_def"),
        {"comment": "指标定义与算法版本注册表；deprecated 只标记不删除"},
    )

    id: Mapped[int] = mapped_column(BIGINT_U, primary_key=True, autoincrement=True)
    metric_code: Mapped[str] = mapped_column(VARCHAR(48), nullable=False)
    name: Mapped[str] = mapped_column(VARCHAR(64), nullable=False, comment="M1：展示名，NOT NULL")
    algorithm_version: Mapped[str] = mapped_column(
        VARCHAR(32), nullable=False, comment="M4：与 metric_code 组成唯一键"
    )
    formula_ref: Mapped[str | None] = mapped_column(
        VARCHAR(128), nullable=True, comment="M2：公式文档锚点，如 docs/02 §9"
    )
    inputs_json: Mapped[dict | None] = mapped_column(
        JSON, nullable=True, comment="M4：输入声明；MySQL JSON 列不设 DEFAULT"
    )
    unit: Mapped[str | None] = mapped_column(VARCHAR(16), nullable=True, comment="M4：口径单位，可空")
    status: Mapped[str] = mapped_column(
        VARCHAR(16), nullable=False, server_default=text("'active'")
    )
    created_at: Mapped[datetime] = mapped_column(DATETIME, nullable=False, server_default=_TS_CREATED)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True, comment="M3：自由备注")


class DailyHealth(Base):
    """每日健康投影：一用户 × 一来源 × 一本地日；同一用户同一天可有两行（两厂商并列）。

    H5：不建 Body Battery 标准字段（禁止重新纳入产品标准指标）。
    """

    __tablename__ = "daily_health"
    __table_args__ = (
        UniqueConstraint("user_id", "source_type", "local_date", name="uk_daily"),
        {"comment": "日粒度健康读优化投影，可由 vendor_metrics 重建"},
    )

    id: Mapped[int] = mapped_column(BIGINT_U, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BIGINT_U, ForeignKey("users.id", ondelete="CASCADE", name="fk_dh_user"), nullable=False
    )
    source_type: Mapped[str] = mapped_column(VARCHAR(16), nullable=False, comment="按来源隔离，禁止跨源合并")
    local_date: Mapped[date] = mapped_column(DATE, nullable=False, comment="身份字段，NOT NULL")
    resting_hr: Mapped[int | None] = mapped_column(SMALLINT, nullable=True)
    hrv_rmssd_ms: Mapped[float | None] = mapped_column(DECIMAL(6, 2), nullable=True)
    hrv_status: Mapped[str | None] = mapped_column(
        VARCHAR(16), nullable=True,
        comment="H8：Garmin 四态 balanced/unbalanced/low/no_status；COROS 不映射到 Garmin 四态",
    )
    sleep_total_s: Mapped[int | None] = mapped_column(
        INTEGER, nullable=True, comment="H1：仅主睡眠实际睡眠时长，不含清醒、不含小睡"
    )
    sleep_score: Mapped[int | None] = mapped_column(SMALLINT, nullable=True)
    sleep_deep_s: Mapped[int | None] = mapped_column(INTEGER, nullable=True)
    sleep_shallow_s: Mapped[int | None] = mapped_column(INTEGER, nullable=True, comment="H2：浅睡命名采用 sleep_shallow_s")
    sleep_rem_s: Mapped[int | None] = mapped_column(INTEGER, nullable=True)
    sleep_awake_s: Mapped[int | None] = mapped_column(INTEGER, nullable=True, comment="H1：清醒时间独立字段")
    sleep_efficiency: Mapped[float | None] = mapped_column(
        DECIMAL(5, 2), nullable=True, comment="H3：只存厂商直供可靠值，Phase 1 不自算"
    )
    respiration_brpm: Mapped[float | None] = mapped_column(
        DECIMAL(4, 1), nullable=True, comment="H4：单位 次/分钟"
    )
    spo2_pct: Mapped[float | None] = mapped_column(DECIMAL(4, 1), nullable=True)
    stress_avg: Mapped[int | None] = mapped_column(SMALLINT, nullable=True)
    training_readiness: Mapped[int | None] = mapped_column(SMALLINT, nullable=True)
    recovery_time_s: Mapped[int | None] = mapped_column(
        INTEGER, nullable=True,
        comment="H6：库内秒，前端转小时；Garmin 小时由适配器换算，COROS 单位未验证前不写入",
    )
    source_metric_ref: Mapped[dict | None] = mapped_column(
        JSON, nullable=True, comment="来源指标引用（精简，不含整包原文）"
    )
    built_from: Mapped[dict | None] = mapped_column(
        JSON, nullable=True, comment="H7：构建来源版本戳；内部结构留 T09"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DATETIME, nullable=False, server_default=_TS_CREATED, onupdate=func.now()
    )


__all__ = ["VendorMetric", "ComputedMetric", "MetricDefinition", "DailyHealth"]
