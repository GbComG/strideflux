"""分析端点。

B0/B1 实现共享统计首片（summary / volume）；B2 起补齐 pace / hr / hr-zones /
structure——全部走 AnalysisService，本路由只做参数校验与响应投影。
`/analysis/trend` 提供按本地周滚动的同口径序列。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Query

from app.api.v1.deps import CurrentUser, DbSession
from app.core.errors import ConflictError, ValidationAppError
from app.repository import users as users_repo
from app.schemas.analysis import (
    DistanceDistributionOut,
    FrequencyOut,
    HrOut,
    HrZonesOut,
    PaceOut,
    PaceHrOut,
    PerformanceAnalysisOut,
    PersonalBestOut,
    RecoveryAnalysisOut,
    StructureOut,
    SummaryOut,
    TrainingLoadAnalysisOut,
    ThresholdAnalysisOut,
    TrendOut,
    VolumeOut,
)
from app.services.analysis import get_analysis_service
from app.services.hr_zones import can_compute_hr_zones, missing_baseline_reason
from app.services.personal_best import get_personal_best_service
from app.services.performance_analysis import get_performance_service
from app.services.recovery_analysis import get_recovery_service
from app.services.threshold_analysis import get_threshold_service
from app.services.training_load_analysis import get_training_load_service
from app.services.vendor_health import BATTERY_CODES, health_rows

router = APIRouter(tags=["analysis"])

@router.get("/analysis/summary", response_model=SummaryOut, summary="区间汇总指标")
def summary(
    user: CurrentUser,
    db: DbSession,
    range: str = Query(default="30d"),
    start: datetime | None = Query(default=None),
    end: datetime | None = Query(default=None),
    as_of: datetime | None = Query(default=None),
    include_simulated: bool = Query(default=False),
) -> SummaryOut:
    return SummaryOut(**get_analysis_service().summary(
        user.user_id,
        db,
        range_key=range,
        start=start,
        end=end,
        as_of=as_of,
        include_simulated=include_simulated,
    ))


@router.get("/analysis/volume", response_model=VolumeOut, summary="跑量趋势")
def volume(
    user: CurrentUser,
    db: DbSession,
    range: str = Query(default="30d"),
    start: datetime | None = Query(default=None),
    end: datetime | None = Query(default=None),
    as_of: datetime | None = Query(default=None),
    include_simulated: bool = Query(default=False),
    group_by: str = Query(default="week"),
) -> VolumeOut:
    return VolumeOut(**get_analysis_service().volume(
        user.user_id,
        db,
        range_key=range,
        start=start,
        end=end,
        as_of=as_of,
        include_simulated=include_simulated,
        group_by=group_by,
    ))


@router.get("/analysis/pace", response_model=PaceOut, summary="配速趋势")
def pace(
    user: CurrentUser,
    db: DbSession,
    range: str = Query(default="30d"),
    start: datetime | None = Query(default=None),
    end: datetime | None = Query(default=None),
    as_of: datetime | None = Query(default=None),
    include_simulated: bool = Query(default=False),
    group_by: str = Query(default="week"),
) -> PaceOut:
    return PaceOut(**get_analysis_service().pace(
        user.user_id,
        db,
        range_key=range,
        start=start,
        end=end,
        as_of=as_of,
        include_simulated=include_simulated,
        group_by=group_by,
    ))


@router.get("/analysis/hr", response_model=HrOut, summary="心率趋势")
def hr(
    user: CurrentUser,
    db: DbSession,
    range: str = Query(default="30d"),
    start: datetime | None = Query(default=None),
    end: datetime | None = Query(default=None),
    as_of: datetime | None = Query(default=None),
    include_simulated: bool = Query(default=False),
    group_by: str = Query(default="week"),
) -> HrOut:
    return HrOut(**get_analysis_service().hr(
        user.user_id,
        db,
        range_key=range,
        start=start,
        end=end,
        as_of=as_of,
        include_simulated=include_simulated,
        group_by=group_by,
    ))


@router.get("/analysis/hr-zones", response_model=HrZonesOut, summary="心率区间分布")
def hr_zones(
    user: CurrentUser,
    db: DbSession,
    range: str = Query(default="30d"),
    start: datetime | None = Query(default=None),
    end: datetime | None = Query(default=None),
    as_of: datetime | None = Query(default=None),
    include_simulated: bool = Query(default=False),
) -> HrZonesOut:
    profile = users_repo.get_profile(user.user_id, db)
    if not can_compute_hr_zones(profile):
        raise ConflictError(
            missing_baseline_reason(profile),
            detail={"next": "在系统设置→身体指标中维护 hr_max 等基线"},
        )
    return HrZonesOut(**get_analysis_service().hr_zones(
        user.user_id,
        db,
        range_key=range,
        start=start,
        end=end,
        as_of=as_of,
        include_simulated=include_simulated,
    ))


@router.get("/analysis/structure", response_model=StructureOut, summary="训练结构分析")
def structure(
    user: CurrentUser,
    db: DbSession,
    range: str = Query(default="30d"),
    start: datetime | None = Query(default=None),
    end: datetime | None = Query(default=None),
    as_of: datetime | None = Query(default=None),
    include_simulated: bool = Query(default=False),
) -> StructureOut:
    return StructureOut(**get_analysis_service().structure(
        user.user_id,
        db,
        range_key=range,
        start=start,
        end=end,
        as_of=as_of,
        include_simulated=include_simulated,
    ))


@router.get("/analysis/distribution", response_model=DistanceDistributionOut, summary="跑步距离分布")
def distribution(
    user: CurrentUser, db: DbSession, range: str = "30d",
    start: datetime | None = None, end: datetime | None = None,
    as_of: datetime | None = None, include_simulated: bool = False,
) -> DistanceDistributionOut:
    return DistanceDistributionOut(**get_analysis_service().distance_distribution(
        user.user_id, db, range_key=range, start=start, end=end, as_of=as_of,
        include_simulated=include_simulated,
    ))


@router.get("/analysis/frequency", response_model=FrequencyOut, summary="训练频率与本地日历")
def frequency(
    user: CurrentUser, db: DbSession, group_by: Literal["week", "month"] = "week",
    range: str = "30d", start: datetime | None = None, end: datetime | None = None,
    as_of: datetime | None = None, include_simulated: bool = False,
    activity_type: str | None = Query(default=None, min_length=1, max_length=32),
) -> FrequencyOut:
    return FrequencyOut(**get_analysis_service().frequency(
        user.user_id, db, range_key=range, start=start, end=end, as_of=as_of,
        group_by=group_by, activity_type=activity_type, include_simulated=include_simulated,
    ))


@router.get("/analysis/pace-hr", response_model=PaceHrOut, summary="活动心率与配速散点")
def pace_hr(
    user: CurrentUser, db: DbSession,
    range: str = "90d", start: datetime | None = None, end: datetime | None = None,
    as_of: datetime | None = None, include_simulated: bool = False,
) -> PaceHrOut:
    return PaceHrOut(**get_analysis_service().pace_hr(
        user.user_id, db, range_key=range, start=start, end=end, as_of=as_of,
        include_simulated=include_simulated,
    ))


@router.get("/analysis/trend", response_model=TrendOut, summary="长期变化分析")
def trend(
    user: CurrentUser, db: DbSession, window: Literal["4w", "8w", "12w"] = "4w",
    metric: Literal["distance", "pace", "hr"] = "distance",
    range: str = "90d", start: datetime | None = None, end: datetime | None = None,
    as_of: datetime | None = None, include_simulated: bool = False,
) -> TrendOut:
    return TrendOut(**get_analysis_service().trend(
        user.user_id, db, window_weeks=int(window[:-1]), metric=metric, range_key=range,
        start=start, end=end, as_of=as_of, include_simulated=include_simulated,
    ))


@router.get("/analysis/personal-best", response_model=PersonalBestOut, summary="个人最佳")
def personal_best(
    user: CurrentUser, db: DbSession,
    scope: Literal["all", "range"] = Query(default="all", description="all=全历史；range=所选周期"),
    range: str = "year", start: datetime | None = None, end: datetime | None = None,
    as_of: datetime | None = None, include_simulated: bool = False,
) -> PersonalBestOut:
    return PersonalBestOut(**get_personal_best_service().personal_best(
        user.user_id, db, scope=scope, range_key=range, start=start, end=end, as_of=as_of,
        include_simulated=include_simulated,
    ))


@router.get(
    "/analysis/training-load",
    response_model=TrainingLoadAnalysisOut,
    summary="自算训练负荷与周期分析",
    description=(
        "基于用户心率基线自算 Edwards 5 区 TRIMP（AU），与厂商原生训练负荷"
        "（/training-metrics/load）相互独立。逐采样心率积分标记 measured；"
        "心率采样覆盖不足或缺失时退回平均心率近似，标记 approximate，两者不混同。"
    ),
)
def training_load(
    user: CurrentUser, db: DbSession,
    range: str = Query(default="90d", description="7d/30d/90d/year/all 或自定义起止"),
    start: datetime | None = None, end: datetime | None = None,
    as_of: datetime | None = None, include_simulated: bool = False,
) -> TrainingLoadAnalysisOut:
    return TrainingLoadAnalysisOut(**get_training_load_service().training_load(
        user.user_id, db, range_key=range, start=start, end=end, as_of=as_of,
        include_simulated=include_simulated,
    ))


@router.get(
    "/analysis/threshold",
    response_model=ThresholdAnalysisOut,
    summary="乳酸阈值相关分析（配置 LTHR + 阈值心率暴露）",
    description=(
        "仅把 user_profiles.hr_lthr 作为用户手动维护的 LTHR（user_reported），"
        "不冒充实验室测定或设备估计。逐采样心率覆盖充分时标 measured，"
        "覆盖不足才用平均心率近似并标 approximate；两者秒数分开返回。"
        "阈值配速、设备 LTHR、实验室乳酸阈值当前均无可靠数据，固定返回不可用。"
    ),
)
def threshold(
    user: CurrentUser, db: DbSession,
    range: str = Query(default="90d", description="7d/30d/90d/year/all 或自定义起止"),
    start: datetime | None = None, end: datetime | None = None,
    as_of: datetime | None = None, include_simulated: bool = False,
) -> ThresholdAnalysisOut:
    return ThresholdAnalysisOut(**get_threshold_service().threshold(
        user.user_id, db, range_key=range, start=start, end=end, as_of=as_of,
        include_simulated=include_simulated,
    ))


@router.get(
    "/analysis/recovery",
    response_model=RecoveryAnalysisOut,
    summary="HRV / 睡眠 / 恢复数据可用性",
    description=(
        "只读投影 daily_health 中已落库的厂商每日健康数据，按来源隔离、不跨源合并。"
        "当前没有健康数据接入时会返回 status=no_data 与缺失字段，"
        "不会自算恢复分数或 readiness；training_readiness 仅按厂商原值展示。"
    ),
)
def recovery(
    user: CurrentUser, db: DbSession,
    range: str = Query(default="90d", description="7d/30d/90d/year/all 或自定义起止"),
    start: datetime | None = None, end: datetime | None = None,
    as_of: datetime | None = None,
) -> RecoveryAnalysisOut:
    return RecoveryAnalysisOut(**get_recovery_service().recovery(
        user.user_id, db, range_key=range, start=start, end=end, as_of=as_of,
    ))


@router.get(
    "/analysis/performance",
    response_model=PerformanceAnalysisOut,
    summary="跑步能力评估与标准距离成绩预测",
    description=(
        "以 PB v1 的实测成绩为锚点，用幂律 T2=T1×(D2/D1)^k 预测其他标准距离；"
        "估算 PB 不参与。实测 ≥3 个且拟合 R²≥0.9 时用个人指数，否则用 Riegel 1.06；"
        "无实测全马时全马指数至少 1.10。预测区间是启发式误差带，不是统计置信区间；"
        "预测不是比赛成绩，锚点也不保证是比赛。"
    ),
)
def performance(
    user: CurrentUser, db: DbSession,
    range: str = Query(default="90d", description="近期窗口：7d/30d/90d/year/all 或自定义起止"),
    start: datetime | None = None, end: datetime | None = None,
    as_of: datetime | None = None, include_simulated: bool = False,
) -> PerformanceAnalysisOut:
    return PerformanceAnalysisOut(**get_performance_service().performance(
        user.user_id, db, range_key=range, start=start, end=end, as_of=as_of,
        include_simulated=include_simulated,
    ))


@router.get("/analysis/body-battery", summary="已保存的 Garmin Body Battery")
def body_battery(user: CurrentUser, db: DbSession, start_date: date, end_date: date) -> dict:
    if not timedelta(0) <= end_date - start_date <= timedelta(days=89):
        raise ValidationAppError("Body Battery 查询窗口为一至九十日")
    rows = health_rows(user.user_id, db, BATTERY_CODES, start_date, end_date)
    return {"items": [
        {"source_type": row.source_type, "local_date": row.local_date.isoformat(),
         "metric_code": row.metric_code, "value": float(row.value_num), "unit": row.unit}
        for row in rows if row.source_type == "garmin_mcp" and row.value_num is not None
    ]}
