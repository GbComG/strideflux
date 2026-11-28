"""B1 共享统计响应 Schema。

字段分两层：
- 兼容既有 Summary 的字段（range/total_distance_m/activity_count/total_duration_s/
  avg_pace_s_per_km/avg_pace_method/avg_hr/includes_simulated/metric_definition_ref）；
- B1 新增的可解释字段（时长口径计数、心率精确值与覆盖率、指标状态、周期元数据）。

既有契约 `Summary.avg_hr` 为 integer：此处保留整数投影，另以 `avg_hr_exact`
返回按活动总耗时加权后的精确值，避免暗改 v1 字段类型。`hr_coverage` 是
0–1 的活动级摘要覆盖率比率，不是采样级心率覆盖率。`b1-v2` 起心率权重改用
活动总耗时，且仅纳入 30–240 bpm（含边界）的有效摘要。
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class AnalysisBase(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SummaryOut(AnalysisBase):
    range: str
    range_start: str
    range_end: str
    range_start_local: str
    range_end_local: str
    timezone: str
    as_of: str
    as_of_local: str
    partial_period: bool

    total_distance_m: float
    activity_count: int
    sample_size: int

    total_duration_s: int
    total_elapsed_s: int
    duration_used_moving_count: int
    duration_fallback_count: int

    avg_pace_s_per_km: float | None
    avg_pace_method: Literal["weighted"]
    pace_valid_count: int

    avg_hr: int | None = Field(
        description="按活动总耗时加权的平均心率整数投影；仅纳入 30–240 bpm 有效摘要"
    )
    avg_hr_exact: float | None = Field(
        description="按活动总耗时加权的平均心率精确值；仅纳入 30–240 bpm 有效摘要"
    )
    hr_valid_count: int = Field(description="具有有效平均心率摘要且总耗时大于 0 的活动数")
    hr_valid_duration_s: int = Field(
        description="具有有效平均心率摘要的活动总耗时合计（秒），不是采样时长"
    )
    hr_coverage: float | None = Field(
        description="活动级摘要覆盖率（0–1）：有有效心率摘要的活动总耗时 / 全部活动总耗时"
    )

    includes_simulated: bool
    activity_types: list[str] = Field(default_factory=list)
    metric_status: dict[str, str] = Field(default_factory=dict)
    reason_codes: list[str] = Field(default_factory=list)
    status: str = "available"
    metric_definition_ref: str = "02 §9"
    algorithm_version: str = "b1-v2"


class VolumeBucket(AnalysisBase):
    bucket: str
    bucket_start: str
    bucket_end: str
    total_distance_m: float
    activity_count: int
    total_duration_s: int
    total_elapsed_s: int
    avg_pace_s_per_km: float | None
    avg_hr: int | None = Field(
        description="按活动总耗时加权的平均心率整数投影；仅纳入 30–240 bpm 有效摘要"
    )
    avg_hr_exact: float | None = Field(
        description="按活动总耗时加权的平均心率精确值；仅纳入 30–240 bpm 有效摘要"
    )
    hr_coverage: float | None = Field(
        description="活动级摘要覆盖率（0–1）：有有效心率摘要的活动总耗时 / 桶内全部活动总耗时"
    )
    status: str


class VolumeOut(AnalysisBase):
    range: str
    range_start: str
    range_end: str
    range_start_local: str
    range_end_local: str
    timezone: str
    as_of: str
    group_by: Literal["day", "week", "month", "year"]
    partial_period: bool
    buckets: list[VolumeBucket] = Field(default_factory=list)
    sample_size: int
    includes_simulated: bool
    activity_types: list[str] = Field(default_factory=list)
    metric_definition_ref: str = "02 §9"
    algorithm_version: str = "b1-v2"


class PacePoint(AnalysisBase):
    bucket: str
    bucket_start: str
    bucket_end: str
    activity_count: int
    total_distance_m: float
    total_duration_s: int
    avg_pace_s_per_km: float | None
    avg_hr: int | None
    status: str


class PaceOut(AnalysisBase):
    range: str
    range_start: str
    range_end: str
    range_start_local: str
    range_end_local: str
    timezone: str
    as_of: str
    group_by: Literal["day", "week", "month", "year"]
    partial_period: bool
    points: list[PacePoint] = Field(default_factory=list)
    sample_size: int
    includes_simulated: bool
    activity_types: list[str] = Field(default_factory=list)
    metric_definition_ref: str = "02 §9"
    algorithm_version: str = "b1-v2"


class HrPoint(AnalysisBase):
    bucket: str
    bucket_start: str
    bucket_end: str
    activity_count: int
    avg_hr: int | None
    avg_hr_exact: float | None
    hr_coverage: float | None
    total_duration_s: int
    status: str


class HrOut(AnalysisBase):
    range: str
    range_start: str
    range_end: str
    range_start_local: str
    range_end_local: str
    timezone: str
    as_of: str
    group_by: Literal["day", "week", "month", "year"]
    partial_period: bool
    points: list[HrPoint] = Field(default_factory=list)
    sample_size: int
    includes_simulated: bool
    activity_types: list[str] = Field(default_factory=list)
    metric_definition_ref: str = "02 §9"
    algorithm_version: str = "b1-v2"


class HrZoneItem(AnalysisBase):
    zone: str
    lower_bpm: int
    upper_bpm: int
    activity_count: int
    seconds: int = Field(description="该强度区间的活动总耗时合计（活动级摘要，非采样级停留时间）")
    percent: float = Field(description="占全部有效心率活动总耗时的比例（0–100）")


class HrZonesOut(AnalysisBase):
    model: Literal["percent_max", "karvonen", "lthr", "manual"]
    zones: list[HrZoneItem] = Field(default_factory=list)
    sample_size: int = Field(description="具有有效平均心率摘要的活动数")
    activity_count: int
    unclassified_seconds: int = Field(default=0, description="落入区间之外或心率缺失的活动耗时合计")
    range: str
    range_start: str
    range_end: str
    timezone: str
    as_of: str
    includes_simulated: bool
    activity_types: list[str] = Field(default_factory=list)
    metric_definition_ref: str = "02 §9"


class StructureItem(AnalysisBase):
    activity_type: str
    activity_count: int
    total_distance_m: float
    total_duration_s: int
    distance_share: float
    duration_share: float
    avg_pace_s_per_km: float | None


class StructureOut(AnalysisBase):
    range: str
    range_start: str
    range_end: str
    timezone: str
    as_of: str
    items: list[StructureItem] = Field(default_factory=list)
    sample_size: int
    includes_simulated: bool
    metric_definition_ref: str = "02 §9"


__all__ = [
    "SummaryOut",
    "VolumeBucket",
    "VolumeOut",
    "PaceOut",
    "PacePoint",
    "HrOut",
    "HrPoint",
    "HrZonesOut",
    "HrZoneItem",
    "StructureOut",
    "StructureItem",
    "PbTolerancePolicy",
    "PbRecord",
    "PbDistanceItem",
    "PersonalBestOut",
    "TrainingLoadModelOut",
    "TrainingLoadZoneOut",
    "TrainingLoadSummaryOut",
    "TrainingLoadWeekOut",
    "TrainingLoadChangeOut",
    "ActivityTrainingLoadOut",
    "TrainingLoadAnalysisOut",
    "ThresholdLthrOut",
    "ThresholdBandOut",
    "ThresholdExposurePartOut",
    "ThresholdCombinedOut",
    "ThresholdExposureOut",
    "ThresholdSummaryOut",
    "ThresholdActivityOut",
    "ThresholdPaceOut",
    "ThresholdDeviceOut",
    "ThresholdLabOut",
    "ThresholdAnalysisOut",
]


class TrendWindow(AnalysisBase):
    weeks: Literal[4, 8, 12]
    alignment: Literal["local_iso_week_end"]


class TrendPoint(AnalysisBase):
    start_local: str
    end_local: str
    value: float | None
    valid_count: int
    method: Literal["sum", "weighted", "duration_weighted"]
    partial: bool


class TrendOut(AnalysisBase):
    metric: Literal["distance", "pace", "hr"]
    unit: Literal["m", "s_per_km", "bpm"]
    timezone: str
    includes_simulated: bool
    window_definition: TrendWindow
    points: list[TrendPoint]
    metric_definition_ref: str
    algorithm_version: str


class PaceHrPoint(AnalysisBase):
    activity_id: int
    activity_type: Literal["running", "trail_running", "treadmill_running"]
    started_at: str
    pace_s_per_km: float
    avg_hr: int


class PaceHrOut(AnalysisBase):
    range_start: str
    range_end: str
    timezone: str
    includes_simulated: bool
    sample_size: int
    points: list[PaceHrPoint]
    metric_definition_ref: str
    algorithm_version: str


class FrequencyDay(AnalysisBase):
    date: date
    start: str
    end: str
    activity_count: int
    activity_types: dict[str, int]


class FrequencyBucket(AnalysisBase):
    bucket: str
    activity_count: int
    active_days: int


class FrequencyOut(AnalysisBase):
    timezone: str
    range_start: str
    range_end: str
    group_by: Literal["week", "month"]
    includes_simulated: bool
    activity_type: str | None
    activity_count: int
    active_days: int
    days: list[FrequencyDay]
    buckets: list[FrequencyBucket]


class DistanceBucket(AnalysisBase):
    lower_m: float
    upper_m: float | None
    activity_count: int
    total_distance_m: float


class DistanceDistributionOut(AnalysisBase):
    timezone: str
    range_start: str
    range_end: str
    includes_simulated: bool
    sample_size: int
    valid_count: int
    bucket_def_version: Literal["run-distance-v1"]
    buckets: list[DistanceBucket]


class PbTolerancePolicy(AnalysisBase):
    activity_total: str
    lap_segment: str
    exact_threshold_m: float
    estimate: str


class PbRecord(AnalysisBase):
    basis: Literal["activity_total", "lap_segment", "average_pace_scaled"]
    precision: Literal["exact", "measured", "estimate"]
    time_s: float = Field(description="覆盖标准距离所用时间（秒），来自活动总时长或连续分段时长")
    pace_s_per_km: float
    activity_id: int
    activity_type: str
    started_at: str
    activity_distance_m: float
    activity_duration_s: int
    covered_distance_m: float = Field(description="实际覆盖距离；activity_total 为活动总距离，估算值为标准距离")
    overshoot_m: float = Field(description="覆盖距离超出标准距离的部分；估算值恒为 0")
    lap_index_start: int | None = None
    lap_index_end: int | None = None
    tolerance_m: float
    duration_source: Literal["elapsed"] = "elapsed"


class PbDistanceItem(AnalysisBase):
    distance_key: Literal["5k", "10k", "half", "full"]
    label: str
    distance_m: float
    status: Literal["available", "estimated_only", "no_data"]
    best: PbRecord | None = Field(default=None, description="实测成绩；只有 activity_total 或 lap_segment")
    best_estimate: PbRecord | None = Field(
        default=None, description="按活动平均速度折算的参考值，不参与 PB 排名"
    )
    measured_candidates: int
    estimate_candidates: int
    activity_tolerance_m: float
    lap_tolerance_m: float
    reason_codes: list[str] = Field(default_factory=list)


class PersonalBestOut(AnalysisBase):
    scope: Literal["all", "range"]
    range_start: str
    range_end: str
    timezone: str
    as_of: str
    includes_simulated: bool
    activity_types: list[str] = Field(default_factory=list)
    distance_def_version: Literal["pb-distance-v1"]
    tolerance_policy: PbTolerancePolicy
    items: list[PbDistanceItem]
    sample_size: int
    metric_definition_ref: str
    algorithm_version: str


class TrainingLoadModelOut(AnalysisBase):
    id: Literal["edwards_trimp_v1"]
    units: Literal["AU"]
    zone_weights: dict[str, int]
    stream_coverage_threshold: float
    max_stream_gap_s: int
    description: str
    reference: str


class TrainingLoadZoneOut(AnalysisBase):
    zone: str
    lower_bpm: int
    upper_bpm: int


class TrainingLoadSummaryOut(AnalysisBase):
    activity_count: int
    computable_count: int
    stream_measured_count: int
    avg_estimate_count: int
    uncomputable_count: int
    total_load_au: float | None = Field(
        default=None, description="可计算活动的负荷合计；全部不可计算时为 null，不补 0"
    )
    coverage_ratio: float
    load_complete: bool = Field(description="区间内是否所有活动都有可计算负荷")
    profile_ready: bool
    missing_reason: str | None = None
    history_start: str | None = None
    load_history_start: str | None = None


class TrainingLoadWeekOut(AnalysisBase):
    week: str
    week_start_local: str
    week_end_local: str
    week_start: str
    week_end: str
    partial: bool
    load_au: float | None = Field(
        default=None, description="该周可计算负荷合计；有活动但全部不可计算时为 null"
    )
    activity_count: int
    measured_count: int
    approximate_count: int
    uncomputable_count: int
    acute_7d_load_au: float | None = None
    chronic_28d_load_au: float | None = None
    chronic_weekly_avg_au: float | None = None
    acwr: float | None = None
    acwr_status: Literal["below_reference", "within_reference", "above_reference", "unknown"]
    chronic_complete: bool
    reason_codes: list[str] = Field(default_factory=list)


class TrainingLoadChangeOut(AnalysisBase):
    reference_week_start_local: str | None = None
    week_over_week_pct: float | None = None
    four_week_block_pct: float | None = None
    reason_codes: list[str] = Field(default_factory=list)


class ActivityTrainingLoadOut(AnalysisBase):
    activity_id: int
    activity_type: str
    started_at: str
    duration_s: int
    avg_hr: int | None = None
    load_au: float | None = None
    method: Literal["stream_zone_trimp", "avg_hr_zone_trimp"] | None = None
    precision: Literal["measured", "approximate"] | None = None
    hr_source: Literal["stream", "avg_hr"] | None = None
    stream_coverage: float | None = None
    zone_seconds: dict[str, float] = Field(default_factory=dict)
    below_zone_seconds: float | None = None
    max_zone: str | None = None
    stream_avg_hr: float | None = None
    reason_codes: list[str] = Field(default_factory=list)


class TrainingLoadAnalysisOut(AnalysisBase):
    range: str
    range_start: str
    range_end: str
    range_start_local: str
    range_end_local: str
    timezone: str
    as_of: str
    as_of_local: str
    partial_period: bool
    includes_simulated: bool
    activity_types: list[str] = Field(default_factory=list)
    zone_model: str | None = None
    zone_boundaries: list[TrainingLoadZoneOut] = Field(default_factory=list)
    load_model: TrainingLoadModelOut
    summary: TrainingLoadSummaryOut
    weeks: list[TrainingLoadWeekOut]
    change: TrainingLoadChangeOut
    activities: list[ActivityTrainingLoadOut]
    activity_items_total: int
    activity_items_truncated: bool
    metric_definition_ref: str
    algorithm_version: str


class ThresholdLthrOut(AnalysisBase):
    available: bool
    bpm: int | None = None
    source: Literal["user_profile_manual"] | None = None
    precision: Literal["user_reported"] | None = None
    is_lab_measured: bool
    is_device_estimate: bool
    reason: str | None = None
    note: str
    warnings: list[str] = Field(default_factory=list)


class ThresholdBandOut(AnalysisBase):
    id: str
    label: str
    lower_pct: float
    upper_pct: float | None = None
    lower_bpm: int
    upper_bpm: int | None = None


class ThresholdExposurePartOut(AnalysisBase):
    seconds_by_band: dict[str, float]
    total_seconds: float
    activity_count: int


class ThresholdCombinedOut(ThresholdExposurePartOut):
    measured_share: float


class ThresholdExposureOut(AnalysisBase):
    measured: ThresholdExposurePartOut
    approximate: ThresholdExposurePartOut
    combined: ThresholdCombinedOut


class ThresholdSummaryOut(AnalysisBase):
    activity_count: int
    measured_count: int
    approximate_count: int
    uncomputable_count: int
    coverage_ratio: float
    measured_time_share: float
    measured_time_at_or_above_lthr_s: float
    approximate_time_at_or_above_lthr_s: float
    combined_time_at_or_above_lthr_s: float
    confidence: Literal["high", "medium", "low", "unknown"]


class ThresholdActivityOut(AnalysisBase):
    activity_id: int
    activity_type: str
    started_at: str
    duration_s: int
    avg_hr: int | None = None
    precision: Literal["measured", "approximate"] | None = None
    stream_coverage: float | None = None
    time_at_or_above_lthr_s: float
    max_band: str | None = None
    reason_codes: list[str] = Field(default_factory=list)


class ThresholdPaceOut(AnalysisBase):
    available: bool
    value_s_per_km: float | None = None
    source: str | None = None
    reason: str
    note: str


class ThresholdDeviceOut(AnalysisBase):
    available: bool
    bpm: int | None = None
    source: str | None = None
    reason: str
    note: str


class ThresholdLabOut(AnalysisBase):
    available: bool
    value: float | None = None
    reason: str
    note: str


class VendorThresholdOut(AnalysisBase):
    source_type: Literal["garmin_mcp", "coros_mcp"]
    metric_code: Literal["threshold.running_hr", "threshold.running_pace"]
    unit: Literal["bpm", "s_per_km"]
    value: float
    local_date: str
    measured_at: str | None = None


class ThresholdAnalysisOut(AnalysisBase):
    range: str
    range_start: str
    range_end: str
    range_start_local: str
    range_end_local: str
    timezone: str
    as_of: str
    as_of_local: str
    partial_period: bool
    includes_simulated: bool
    activity_types: list[str] = Field(default_factory=list)
    lthr: ThresholdLthrOut
    bands: list[ThresholdBandOut]
    exposure: ThresholdExposureOut
    summary: ThresholdSummaryOut
    activities: list[ThresholdActivityOut]
    activity_items_total: int
    activity_items_truncated: bool
    threshold_pace: ThresholdPaceOut
    device_estimate: ThresholdDeviceOut
    lab_measurement: ThresholdLabOut
    vendor_estimates: list[VendorThresholdOut] = Field(default_factory=list)
    metric_definition_ref: str
    algorithm_version: str


class RecoveryObservationOut(AnalysisBase):
    local_date: str
    source_type: str
    resting_hr: int | None = None
    hrv_rmssd_ms: float | None = None
    hrv_nightly_ms: float | None = None
    hrv_status: str | None = None
    hrv_window_end: str | None = None
    sleep_started_at: str | None = None
    sleep_ended_at: str | None = None
    sleep_stage_ratios_pct: dict[str, float] = Field(default_factory=dict)
    sleep_total_s: int | None = None
    sleep_score: int | None = None
    sleep_deep_s: int | None = None
    sleep_shallow_s: int | None = None
    sleep_rem_s: int | None = None
    sleep_awake_s: int | None = None
    sleep_efficiency: float | None = None
    respiration_brpm: float | None = None
    spo2_pct: float | None = None
    stress_avg: int | None = None
    training_readiness: int | None = None
    recovery_time_s: int | None = None


class RecoveryFieldAvailabilityOut(AnalysisBase):
    field: str
    rows_with_value: int
    coverage_ratio: float


class RecoveryScoreOut(AnalysisBase):
    available: bool
    value: float | None = None
    reason: str
    note: str


class RecoveryAnalysisOut(AnalysisBase):
    range: str
    range_start: str
    range_end: str
    range_start_local: str
    range_end_local: str
    timezone: str
    as_of: str
    as_of_local: str
    partial_period: bool
    status: Literal["ok", "no_data"]
    reason_codes: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    data_source: str
    source_count: int
    sources: list[str] = Field(default_factory=list)
    days_with_data: int
    latest_date: str | None = None
    observations_total: int
    observations: list[RecoveryObservationOut] = Field(default_factory=list)
    latest_by_source: list[RecoveryObservationOut] = Field(default_factory=list)
    field_availability: list[RecoveryFieldAvailabilityOut] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    recovery_score: RecoveryScoreOut
    readiness_score: RecoveryScoreOut
    ingestion_conditions: list[str] = Field(default_factory=list)
    metric_definition_ref: str
    algorithm_version: str


class PerformanceModelFitOut(AnalysisBase):
    r2: float
    points: int
    min_r2: float


class PerformanceModelOut(AnalysisBase):
    id: Literal["runnerdata_performance_power_law_v1"]
    source: Literal["personal_fit", "riegel_1.06"]
    exponent: float
    fit: PerformanceModelFitOut | None = None
    marathon_min_exponent: float
    policy: dict[str, object]
    references: list[str] = Field(default_factory=list)


class PerformanceAnchorOut(AnalysisBase):
    distance_key: Literal["5k", "10k", "half", "full"]
    label: str
    distance_m: float
    time_s: float
    pace_s_per_km: float
    started_at: str
    activity_id: int
    basis: Literal["activity_total", "lap_segment"]
    precision: Literal["exact", "measured"]


class PerformanceActualOut(AnalysisBase):
    time_s: float
    pace_s_per_km: float
    started_at: str
    activity_id: int
    basis: Literal["activity_total", "lap_segment"]
    precision: Literal["exact", "measured"]


class PerformancePredictionOut(AnalysisBase):
    time_s: int
    pace_s_per_km: float
    lower_s: int
    upper_s: int
    lower_margin_pct: float
    upper_margin_pct: float
    anchor_count: int
    anchor_distance_keys: list[str] = Field(default_factory=list)
    spread_pct: float
    confidence: Literal["high", "medium", "low"]
    reason_codes: list[str] = Field(default_factory=list)


class PerformanceTargetOut(AnalysisBase):
    distance_key: Literal["5k", "10k", "half", "full"]
    label: str
    distance_m: float
    status: Literal["actual", "predicted", "unavailable"]
    actual: PerformanceActualOut | None = None
    prediction: PerformancePredictionOut | None = None
    model_minus_actual_pct: float | None = None


class PerformanceAbilitySourceOut(AnalysisBase):
    distance_key: Literal["5k", "10k", "half", "full"]
    time_s: float
    started_at: str
    activity_id: int
    derived: bool


class PerformanceAbilityOut(AnalysisBase):
    available: bool
    equivalent_5k_s: int | None = None
    source: PerformanceAbilitySourceOut | None = None
    reason: str | None = None
    note: str


class PerformanceChangeOut(AnalysisBase):
    available: bool
    recent_vs_prior_pct: float | None = None
    direction: Literal["faster", "slower", "unchanged"] | None = None
    baseline: Literal["prior_5k_equivalent"] | None = None
    reason: str | None = None
    note: str


class PerformanceTrainingWeekOut(AnalysisBase):
    week_start: str
    load_au: float | None = None
    acwr: float | None = None
    acwr_status: str
    partial: bool


class PerformanceTrainingContextOut(AnalysisBase):
    available: bool
    used_in_prediction: bool
    range: str
    activity_count: int
    total_distance_km: float
    total_load_au: float | None = None
    load_coverage_ratio: float
    latest_week: PerformanceTrainingWeekOut | None = None
    note: str


class PerformanceSummaryOut(AnalysisBase):
    actual_anchor_count: int
    recent_actual_anchor_count: int
    actual_target_count: int
    predicted_target_count: int
    unavailable_target_count: int
    estimated_pb_excluded_count: int
    all_time_sample_size: int
    recent_sample_size: int
    model_source: Literal["personal_fit", "riegel_1.06"]


class PerformanceAnalysisOut(AnalysisBase):
    range: str
    range_start: str
    range_end: str
    range_start_local: str
    range_end_local: str
    timezone: str
    as_of: str
    as_of_local: str
    partial_period: bool
    includes_simulated: bool
    status: Literal["ok", "no_anchor"]
    reason_codes: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    model: PerformanceModelOut
    anchors: list[PerformanceAnchorOut] = Field(default_factory=list)
    targets: list[PerformanceTargetOut]
    current_ability: PerformanceAbilityOut
    all_time_ability: PerformanceAbilityOut
    prior_ability: PerformanceAbilityOut
    change: PerformanceChangeOut
    training_context: PerformanceTrainingContextOut
    summary: PerformanceSummaryOut
    metric_definition_ref: str
    algorithm_version: str
