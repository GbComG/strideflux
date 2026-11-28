/**
 * 与后端契约（docs/contracts/openapi.yaml v1.2 / v1.5.0）字段一致的类型定义。
 * 规则：字段名、单位、可空性与契约逐字对应；前端不新增派生字段、不做统计计算。
 */

/** 错误归一化结构：{code, message, detail, request_id}（契约 components.schemas.Error） */
export interface ApiErrorPayload {
  code: string;
  message: string;
  /**
   * FastAPI 422 返回数组；404/501 通常是对象或 null。
   * 这里保留真实响应形状，不把 detail 假定为对象。
   */
  detail?: unknown;
  request_id?: string;
}

/** 分页元信息（契约 components.schemas.Page） */
export interface Page {
  page: number;
  page_size: number;
  total: number;
}

export type SourceType = 'manual' | 'coros_mcp' | 'garmin_mcp';

/** 健康检查（GET /system/health） */
export interface HealthResponse {
  status: 'ok' | 'degraded';
  db: 'ok' | 'down';
  version: string;
  migration: string;
}

/**
 * 版本信息（契约 components.schemas → GET /system/version 200 响应体）。
 * 与 backend/app/schemas/system.py::VersionResponse 字段逐一对齐；
 * contract 字段用于核对"当前运行的契约版本"（如 `openapi.yaml@1.5.0 + schema.sql@v1.5`）。
 */
export interface VersionResponse {
  name: string;
  version: string;
  api_version: string;
  env: string;
  python: string;
  contract: string;
}

/** 训练记录列表项（契约 components.schemas.Activity） */
export interface Activity {
  id: number;
  activity_type: string;
  started_at: string;
  duration_s: number;
  moving_duration_s: number | null;
  distance_m: number;
  avg_pace_s_per_km: number | null;
  best_pace_s_per_km: number | null;
  avg_hr: number | null;
  max_hr: number | null;
  elevation_gain_m: number | null;
  title: string | null;
  source_count: number;
  sources: SourceType[];
  is_simulated: boolean;
  is_manual_edited: boolean;
}

/** 心率区间边界（后端实际返回形状；不是时长分布） */
export interface HrZoneBoundary {
  zone: 'Z1' | 'Z2' | 'Z3' | 'Z4' | 'Z5';
  lower_bpm: number;
  upper_bpm: number;
}

/** LLM 连接状态（GET /settings.llm；密钥只回显 configured 布尔，永不返回明文） */
export interface LlmSettingsStatus {
  base_url: string | null;
  model: string | null;
  api_key_configured: boolean;
  has_model_profiles?: boolean;
  temperature: number | null;
  max_tokens: number | null;
  /** 本机 AES-GCM 根密钥是否可用（不返回任何密钥材料） */
  root_key_configured?: boolean;
  root_key_source?: 'none' | 'environment' | 'dpapi';
}

/** 模型供应商预设（GET /settings/llm/presets；只是地址模板，不代表兼容性承诺） */
export interface LlmProviderPreset {
  id: string;
  label: string;
  base_url: string;
  models: string[];
  note: string;
  local: boolean;
  compatibility: 'openai_compatible_documented';
}

export interface LlmProviderPresetList {
  presets: LlmProviderPreset[];
}

/** 连接测试结果（POST /settings/llm/test；失败也是 200，按 status 区分） */
export interface LlmConnectionTestResult {
  status: string;
  error_type: string | null;
  message: string;
  latency_ms: number;
  model: string | null;
  http_status: number | null;
}

/** 用户设置（GET /settings，契约 components.schemas.Settings） */
export interface SettingsResponse {
  preferences: Record<string, unknown>;
  llm: LlmSettingsStatus;
}

/** 心率区间模型（契约 Profile.hr_zone_model） */
export type HrZoneModel = 'percent_max' | 'karvonen' | 'lthr' | 'manual';

/** 身体指标档案（GET /profile/me，契约 components.schemas.Profile） */
export interface Profile {
  display_name: string | null;
  weight_kg: number | null;
  height_cm: number | null;
  birth_year: number | null;
  hr_max: number | null;
  hr_rest: number | null;
  hr_lthr: number | null;
  timezone: string;
  hr_zone_model: HrZoneModel;
  hr_zones: HrZoneBoundary[] | null;
  preferred_units: 'metric' | 'imperial';
  week_start: number;
  exclude_simulated: boolean;
  custom_activity_types: Record<string, unknown> | null;
}

/**
 * PUT /profile/me 请求体。
 * 后端 `exclude_none=True`：传 null 会被剥离、不清空已存值；
 * 前端空数值字段一律省略，不主动清空基线。
 */
export interface ProfileUpdate {
  display_name?: string | null;
  weight_kg?: number | null;
  height_cm?: number | null;
  birth_year?: number | null;
  hr_max?: number | null;
  hr_rest?: number | null;
  hr_lthr?: number | null;
  timezone?: string;
  hr_zone_model?: HrZoneModel;
  preferred_units?: 'metric' | 'imperial';
  week_start?: number;
  exclude_simulated?: boolean;
}

/** 训练详情（契约 components.schemas.ActivityDetail） */
export interface ActivityDetail extends Activity {
  calories: number | null;
  elevation_loss_m: number | null;
  note: string | null;
  available_fields: string[];
  missing_fields: string[];
  hr_zones: HrZoneBoundary[] | null;
  avg_cadence_spm?: number | null;
  avg_power_w?: number | null;
  avg_stride_m?: number | null;
  training_load?: number | null;
  training_load_source?: "garmin_mcp" | "coros_mcp" | null;
  moving_avg_pace_s_per_km?: number | null;
  aerobic_te?: number | null;
  anaerobic_te?: number | null;
  training_focus?: string | null;
  performance?: string | null;
}

export interface ActivityLap {
  lap_index: number;
  elevation_gain_m?: number | null;
  elevation_loss_m?: number | null;
  avg_cadence_spm?: number | null;
  avg_power_w?: number | null;
  distance_m: number;
  duration_s: number;
  avg_pace_s_per_km: number | null;
  avg_hr: number | null;
  max_hr: number | null;
}

export interface ActivityLaps {
  items: ActivityLap[];
  primary_group?: string | null;
  groups?: Record<string, { lap_count: number; distance_m: number | null; items: ActivityLap[] }>;
}

/** 列表查询参数（契约 GET /activities） */
export interface ListActivitiesParams {
  page?: number;
  page_size?: number;
  start?: string;
  end?: string;
  end_exclusive?: boolean;
  activity_type?: string;
  distance_min?: number;
  distance_max?: number;
  pace_min?: number;
  pace_max?: number;
  hr_min?: number;
  hr_max?: number;
  q?: string;
  include_simulated?: boolean;
}

/** 训练记录分页响应（Page + items） */
export interface ActivityPage extends Page {
  items: Activity[];
}

/** B1 摘要（GET /analysis/summary）；字段与 backend/app/schemas/analysis.py 对齐 */
export interface AnalysisSummary {
  range: string;
  range_start: string;
  range_end: string;
  range_start_local: string;
  range_end_local: string;
  timezone: string;
  as_of: string;
  as_of_local: string;
  partial_period: boolean;

  total_distance_m: number;
  activity_count: number;
  sample_size: number;

  total_duration_s: number;
  total_elapsed_s: number;
  duration_used_moving_count: number;
  duration_fallback_count: number;

  avg_pace_s_per_km: number | null;
  avg_pace_method: 'weighted';
  pace_valid_count: number;

  avg_hr: number | null;
  avg_hr_exact: number | null;
  hr_valid_count: number;
  hr_valid_duration_s: number;
  /** 0–1 活动级摘要覆盖率，不是采样级覆盖率 */
  hr_coverage: number | null;

  includes_simulated: boolean;
  activity_types: string[];
  metric_status: Record<string, string>;
  reason_codes: string[];
  status: string;
  metric_definition_ref: string;
  algorithm_version: string;
}

/** 日/周/月桶（GET /analysis/volume）；空桶不补零 */
export interface VolumeBucket {
  bucket: string;
  bucket_start: string;
  bucket_end: string;
  total_distance_m: number;
  activity_count: number;
  total_duration_s: number;
  total_elapsed_s: number;
  avg_pace_s_per_km: number | null;
  avg_hr: number | null;
  avg_hr_exact: number | null;
  hr_coverage: number | null;
  status: string;
}

export interface AnalysisVolume {
  range: string;
  range_start: string;
  range_end: string;
  range_start_local: string;
  range_end_local: string;
  timezone: string;
  as_of: string;
  group_by: 'day' | 'week' | 'month' | 'year';
  partial_period: boolean;
  buckets: VolumeBucket[];
  sample_size: number;
  includes_simulated: boolean;
  activity_types: string[];
  metric_definition_ref: string;
  algorithm_version: string;
}

/** 心率区间分布（GET /analysis/hr-zones）：活动级摘要，不是采样级停留时间 */
export interface AnalysisHrZone {
  zone: string;
  lower_bpm: number;
  upper_bpm: number;
  activity_count: number;
  seconds: number;
  percent: number;
}

export interface AnalysisHrZones {
  model: 'percent_max' | 'karvonen' | 'lthr' | 'manual';
  zones: AnalysisHrZone[];
  sample_size: number;
  activity_count: number;
  unclassified_seconds: number;
  range: string;
  range_start: string;
  range_end: string;
  timezone: string;
  as_of: string;
  includes_simulated: boolean;
  activity_types: string[];
  metric_definition_ref: string;
}

/** 分析查询参数（T1 只使用 week/day） */
export interface AnalysisQuery {
  range?: 'week' | 'month' | 'year' | '7d' | '30d' | '90d' | 'custom';
  start?: string;
  end?: string;
  as_of?: string;
  include_simulated?: boolean;
  group_by?: 'day' | 'week' | 'month' | 'year';
}

export interface AnalysisDistribution {
  timezone: string;
  range_start: string;
  range_end: string;
  includes_simulated: boolean;
  sample_size: number;
  valid_count: number;
  bucket_def_version: 'run-distance-v1';
  buckets: { lower_m: number; upper_m: number | null; activity_count: number; total_distance_m: number }[];
}

/** 个人最佳（GET /analysis/personal-best），字段与后端 PbRecord 一一对应。 */
export interface PersonalBestRecord {
  basis: 'activity_total' | 'lap_segment' | 'average_pace_scaled';
  precision: 'exact' | 'measured' | 'estimate';
  time_s: number;
  pace_s_per_km: number;
  activity_id: number;
  activity_type: string;
  started_at: string;
  activity_distance_m: number;
  activity_duration_s: number;
  covered_distance_m: number;
  overshoot_m: number;
  lap_index_start: number | null;
  lap_index_end: number | null;
  tolerance_m: number;
  duration_source: 'elapsed';
}

export interface PersonalBestItem {
  distance_key: '5k' | '10k' | 'half' | 'full';
  label: string;
  distance_m: number;
  status: 'available' | 'estimated_only' | 'no_data';
  best: PersonalBestRecord | null;
  best_estimate: PersonalBestRecord | null;
  measured_candidates: number;
  estimate_candidates: number;
  activity_tolerance_m: number;
  lap_tolerance_m: number;
  reason_codes: string[];
}

export interface AnalysisPersonalBest {
  scope: 'all' | 'range';
  range_start: string;
  range_end: string;
  timezone: string;
  as_of: string;
  includes_simulated: boolean;
  activity_types: string[];
  distance_def_version: 'pb-distance-v1';
  tolerance_policy: {
    activity_total: string;
    lap_segment: string;
    exact_threshold_m: number;
    estimate: string;
  };
  items: PersonalBestItem[];
  sample_size: number;
  metric_definition_ref: string;
  algorithm_version: string;
}

/** 自算训练负荷（GET /analysis/training-load），与厂商 /training-metrics/load 相互独立。 */
export type TrainingLoadPrecision = 'measured' | 'approximate';

export interface TrainingLoadSummary {
  activity_count: number;
  computable_count: number;
  stream_measured_count: number;
  avg_estimate_count: number;
  uncomputable_count: number;
  total_load_au: number | null;
  coverage_ratio: number;
  load_complete: boolean;
  profile_ready: boolean;
  missing_reason: string | null;
  history_start: string | null;
  load_history_start: string | null;
}

export interface TrainingLoadWeek {
  week: string;
  week_start_local: string;
  week_end_local: string;
  week_start: string;
  week_end: string;
  partial: boolean;
  load_au: number | null;
  activity_count: number;
  measured_count: number;
  approximate_count: number;
  uncomputable_count: number;
  acute_7d_load_au: number | null;
  chronic_28d_load_au: number | null;
  chronic_weekly_avg_au: number | null;
  acwr: number | null;
  acwr_status: 'below_reference' | 'within_reference' | 'above_reference' | 'unknown';
  chronic_complete: boolean;
  reason_codes: string[];
}

export interface TrainingLoadChange {
  reference_week_start_local: string | null;
  week_over_week_pct: number | null;
  four_week_block_pct: number | null;
  reason_codes: string[];
}

export interface ActivityTrainingLoad {
  activity_id: number;
  activity_type: string;
  started_at: string;
  duration_s: number;
  avg_hr: number | null;
  load_au: number | null;
  method: 'stream_zone_trimp' | 'avg_hr_zone_trimp' | null;
  precision: TrainingLoadPrecision | null;
  hr_source: 'stream' | 'avg_hr' | null;
  stream_coverage: number | null;
  zone_seconds: Record<string, number>;
  below_zone_seconds: number | null;
  max_zone: string | null;
  stream_avg_hr: number | null;
  reason_codes: string[];
}

export interface AnalysisTrainingLoad {
  range: string;
  range_start: string;
  range_end: string;
  range_start_local: string;
  range_end_local: string;
  timezone: string;
  as_of: string;
  as_of_local: string;
  partial_period: boolean;
  includes_simulated: boolean;
  activity_types: string[];
  zone_model: string | null;
  zone_boundaries: { zone: string; lower_bpm: number; upper_bpm: number }[];
  load_model: {
    id: 'edwards_trimp_v1';
    units: 'AU';
    zone_weights: Record<string, number>;
    stream_coverage_threshold: number;
    max_stream_gap_s: number;
    description: string;
    reference: string;
  };
  summary: TrainingLoadSummary;
  weeks: TrainingLoadWeek[];
  change: TrainingLoadChange;
  activities: ActivityTrainingLoad[];
  activity_items_total: number;
  activity_items_truncated: boolean;
  metric_definition_ref: string;
  algorithm_version: string;
}

/** 乳酸阈值相关分析：配置 LTHR 与相对强度暴露；阈值配速/设备/实验室固定不可用。 */
export type ThresholdConfidence = 'high' | 'medium' | 'low' | 'unknown';

export interface ThresholdBand {
  id: 'lt_80' | '80_90' | '90_100' | 'ge_100';
  label: string;
  lower_pct: number;
  upper_pct: number | null;
  lower_bpm: number;
  upper_bpm: number | null;
}

export interface ThresholdExposurePart {
  seconds_by_band: Record<string, number>;
  total_seconds: number;
  activity_count: number;
}

export interface ThresholdAnalysis {
  range: string;
  range_start: string;
  range_end: string;
  range_start_local: string;
  range_end_local: string;
  timezone: string;
  as_of: string;
  as_of_local: string;
  partial_period: boolean;
  includes_simulated: boolean;
  activity_types: string[];
  lthr: {
    available: boolean;
    bpm: number | null;
    source: 'user_profile_manual' | null;
    precision: 'user_reported' | null;
    is_lab_measured: boolean;
    is_device_estimate: boolean;
    reason: string | null;
    note: string;
    warnings: string[];
  };
  bands: ThresholdBand[];
  exposure: {
    measured: ThresholdExposurePart;
    approximate: ThresholdExposurePart;
    combined: ThresholdExposurePart & { measured_share: number };
  };
  summary: {
    activity_count: number;
    measured_count: number;
    approximate_count: number;
    uncomputable_count: number;
    coverage_ratio: number;
    measured_time_share: number;
    measured_time_at_or_above_lthr_s: number;
    approximate_time_at_or_above_lthr_s: number;
    combined_time_at_or_above_lthr_s: number;
    confidence: ThresholdConfidence;
  };
  activities: {
    activity_id: number;
    activity_type: string;
    started_at: string;
    duration_s: number;
    avg_hr: number | null;
    precision: 'measured' | 'approximate' | null;
    stream_coverage: number | null;
    time_at_or_above_lthr_s: number;
    max_band: string | null;
    reason_codes: string[];
  }[];
  activity_items_total: number;
  activity_items_truncated: boolean;
  threshold_pace: {
    available: boolean;
    value_s_per_km: number | null;
    source: string | null;
    reason: string;
    note: string;
  };
  device_estimate: {
    available: boolean;
    bpm: number | null;
    source: string | null;
    reason: string;
    note: string;
  };
  lab_measurement: { available: boolean; value: number | null; reason: string; note: string };
  vendor_estimates?: {
    source_type: 'garmin_mcp' | 'coros_mcp';
    metric_code: 'threshold.running_hr' | 'threshold.running_pace';
    unit: 'bpm' | 's_per_km';
    value: number;
    local_date: string;
    measured_at: string | null;
  }[];
  metric_definition_ref: string;
  algorithm_version: string;
}

export interface RecoveryObservation {
  local_date: string;
  source_type: string;
  resting_hr: number | null;
  hrv_rmssd_ms: number | null;
  hrv_nightly_ms?: number | null;
  hrv_window_end?: string | null;
  sleep_started_at?: string | null;
  sleep_ended_at?: string | null;
  sleep_stage_ratios_pct?: Partial<Record<'deep' | 'light' | 'rem', number>>;
  hrv_status: string | null;
  sleep_total_s: number | null;
  sleep_score: number | null;
  sleep_deep_s: number | null;
  sleep_shallow_s: number | null;
  sleep_rem_s: number | null;
  sleep_awake_s: number | null;
  sleep_efficiency: number | null;
  respiration_brpm: number | null;
  spo2_pct: number | null;
  stress_avg: number | null;
  training_readiness: number | null;
  recovery_time_s: number | null;
}

export interface RecoveryAnalysis {
  range: string;
  range_start: string;
  range_end: string;
  range_start_local: string;
  range_end_local: string;
  timezone: string;
  as_of: string;
  as_of_local: string;
  partial_period: boolean;
  status: 'ok' | 'no_data';
  reason_codes: string[];
  warnings: string[];
  data_source: string;
  source_count: number;
  sources: string[];
  days_with_data: number;
  latest_date: string | null;
  observations_total: number;
  observations: RecoveryObservation[];
  latest_by_source: RecoveryObservation[];
  field_availability: { field: string; rows_with_value: number; coverage_ratio: number }[];
  missing_fields: string[];
  recovery_score: { available: boolean; value: number | null; reason: string; note: string };
  readiness_score: { available: boolean; value: number | null; reason: string; note: string };
  ingestion_conditions: string[];
  metric_definition_ref: string;
  algorithm_version: string;
}

export interface FrequencyDay {
  date: string;
  start: string;
  end: string;
  activity_count: number;
  activity_types: Record<string, number>;
}

export interface AnalysisFrequency {
  timezone: string;
  range_start: string;
  range_end: string;
  group_by: 'week' | 'month';
  activity_type: string | null;
  includes_simulated: boolean;
  activity_count: number;
  active_days: number;
  days: FrequencyDay[];
  buckets: { bucket: string; activity_count: number; active_days: number }[];
}

export interface AnalysisPaceHr {
  range_start: string;
  range_end: string;
  timezone: string;
  includes_simulated: boolean;
  sample_size: number;
  points: {
    activity_id: number;
    activity_type: 'running' | 'trail_running' | 'treadmill_running';
    started_at: string;
    pace_s_per_km: number;
    avg_hr: number;
  }[];
  metric_definition_ref: string;
  algorithm_version: string;
}

export type TrendWindow = '4w' | '8w' | '12w';
export type TrendMetric = 'distance' | 'pace' | 'hr';

export interface AnalysisTrend {
  metric: TrendMetric;
  unit: 'm' | 's_per_km' | 'bpm';
  timezone: string;
  includes_simulated: boolean;
  window_definition: { weeks: 4 | 8 | 12; alignment: 'local_iso_week_end' };
  points: {
    start_local: string;
    end_local: string;
    value: number | null;
    valid_count: number;
    method: 'sum' | 'weighted' | 'duration_weighted';
    partial: boolean;
  }[];
  metric_definition_ref: string;
  algorithm_version: string;
}

/** 配速趋势分桶（GET /analysis/pace） */
export interface AnalysisPacePoint {
  bucket: string;
  bucket_start: string;
  bucket_end: string;
  activity_count: number;
  total_distance_m: number;
  total_duration_s: number;
  avg_pace_s_per_km: number | null;
  avg_hr: number | null;
  status: string;
}

export interface AnalysisPace {
  range: string;
  range_start: string;
  range_end: string;
  range_start_local: string;
  range_end_local: string;
  timezone: string;
  as_of: string;
  group_by: string;
  partial_period: boolean;
  points: AnalysisPacePoint[];
  sample_size: number;
  includes_simulated: boolean;
  activity_types: string[];
  metric_definition_ref: string;
  algorithm_version: string;
}

/** 心率趋势分桶（GET /analysis/hr）：覆盖率是该桶活动级摘要的覆盖比例 */
export interface AnalysisHrPoint {
  bucket: string;
  bucket_start: string;
  bucket_end: string;
  activity_count: number;
  avg_hr: number | null;
  avg_hr_exact: number | null;
  hr_coverage: number | null;
  total_duration_s: number;
  status: string;
}

export interface AnalysisHr {
  range: string;
  range_start: string;
  range_end: string;
  range_start_local: string;
  range_end_local: string;
  timezone: string;
  as_of: string;
  group_by: string;
  partial_period: boolean;
  points: AnalysisHrPoint[];
  sample_size: number;
  includes_simulated: boolean;
  activity_types: string[];
  metric_definition_ref: string;
  algorithm_version: string;
}

/** 训练结构（GET /analysis/structure）：按运动类型汇总 */
export interface AnalysisStructureItem {
  activity_type: string;
  activity_count: number;
  total_distance_m: number;
  total_duration_s: number;
  distance_share: number;
  duration_share: number;
  avg_pace_s_per_km: number | null;
}

export interface AnalysisStructure {
  range: string;
  range_start: string;
  range_end: string;
  timezone: string;
  as_of: string;
  items: AnalysisStructureItem[];
  sample_size: number;
  includes_simulated: boolean;
  metric_definition_ref: string;
}

/** 轨迹采样点（契约 components.schemas.Streams.points 单项） */
export interface TrackPoint {
  t: number;
  v?: number | null;
  lat?: number | null;
  lon?: number | null;
}

/** 采样流响应（GET /activities/{id}/streams） */
export interface ActivityStream {
  activity_id: number;
  stream_type: string;
  sampled: boolean;
  original_points: number;
  points: TrackPoint[];
}

/**
 * 数据源状态（8 值，已按后端 models/source.py 与契约同步）。
 * T1 只做只读展示；连接/测试/能力/同步接口仍为 501，不做成功态交互。
 */
export type DataSourceStatus =
  | 'unconfigured'
  | 'configured'
  | 'connecting'
  | 'connected'
  | 'syncing'
  | 'sync_failed'
  | 'reauthorization_required'
  | 'disabled';

/** 数据源（契约 components.schemas.DataSource） */
export interface DataSource {
  id: number;
  source_type: SourceType;
  name: string;
  implementation: string | null;
  status: DataSourceStatus;
  is_enabled: boolean;
  schedule_enabled: boolean;
  last_connected_at: string | null;
  last_synced_at: string | null;
  last_sync_result: string | null;
  credential_hint: string | null;
}/** 跑步能力与标准距离预测（GET /analysis/performance）。预测不等于比赛成绩。 */
export type PerformanceDistanceKey = '5k' | '10k' | 'half' | 'full';
export type PerformanceConfidence = 'high' | 'medium' | 'low';

export interface PerformanceModelFit {
  r2: number;
  points: number;
  min_r2: number;
}

export interface PerformanceModel {
  id: 'runnerdata_performance_power_law_v1';
  source: 'personal_fit' | 'riegel_1.06';
  exponent: number;
  fit: PerformanceModelFit | null;
  marathon_min_exponent: number;
  policy: Record<string, unknown>;
  references: string[];
}

export interface PerformanceAnchor {
  distance_key: PerformanceDistanceKey;
  label: string;
  distance_m: number;
  time_s: number;
  pace_s_per_km: number;
  started_at: string;
  activity_id: number;
  basis: 'activity_total' | 'lap_segment';
  precision: 'exact' | 'measured';
}

export interface PerformanceActual {
  time_s: number;
  pace_s_per_km: number;
  started_at: string;
  activity_id: number;
  basis: 'activity_total' | 'lap_segment';
  precision: 'exact' | 'measured';
}

export interface PerformancePrediction {
  time_s: number;
  pace_s_per_km: number;
  lower_s: number;
  upper_s: number;
  lower_margin_pct: number;
  upper_margin_pct: number;
  anchor_count: number;
  anchor_distance_keys: PerformanceDistanceKey[];
  spread_pct: number;
  confidence: PerformanceConfidence;
  reason_codes: string[];
}

export interface PerformanceTarget {
  distance_key: PerformanceDistanceKey;
  label: string;
  distance_m: number;
  status: 'actual' | 'predicted' | 'unavailable';
  actual: PerformanceActual | null;
  prediction: PerformancePrediction | null;
  model_minus_actual_pct: number | null;
}

export interface PerformanceAbilitySource {
  distance_key: PerformanceDistanceKey;
  time_s: number;
  started_at: string;
  activity_id: number;
  derived: boolean;
}

export interface PerformanceAbility {
  available: boolean;
  equivalent_5k_s: number | null;
  source: PerformanceAbilitySource | null;
  reason: string | null;
  note: string;
}

export interface PerformanceChange {
  available: boolean;
  recent_vs_prior_pct: number | null;
  direction: 'faster' | 'slower' | 'unchanged' | null;
  baseline: 'prior_5k_equivalent' | null;
  reason: string | null;
  note: string;
}

export interface PerformanceTrainingWeek {
  week_start: string;
  load_au: number | null;
  acwr: number | null;
  acwr_status: string;
  partial: boolean;
}

export interface PerformanceTrainingContext {
  available: boolean;
  used_in_prediction: boolean;
  range: string;
  activity_count: number;
  total_distance_km: number;
  total_load_au: number | null;
  load_coverage_ratio: number;
  latest_week: PerformanceTrainingWeek | null;
  note: string;
}

export interface PerformanceSummary {
  actual_anchor_count: number;
  recent_actual_anchor_count: number;
  actual_target_count: number;
  predicted_target_count: number;
  unavailable_target_count: number;
  estimated_pb_excluded_count: number;
  all_time_sample_size: number;
  recent_sample_size: number;
  model_source: 'personal_fit' | 'riegel_1.06';
}

export interface AnalysisPerformance {
  range: string;
  range_start: string;
  range_end: string;
  range_start_local: string;
  range_end_local: string;
  timezone: string;
  as_of: string;
  as_of_local: string;
  partial_period: boolean;
  includes_simulated: boolean;
  status: 'ok' | 'no_anchor';
  reason_codes: string[];
  warnings: string[];
  model: PerformanceModel;
  anchors: PerformanceAnchor[];
  targets: PerformanceTarget[];
  current_ability: PerformanceAbility;
  all_time_ability: PerformanceAbility;
  prior_ability: PerformanceAbility;
  change: PerformanceChange;
  training_context: PerformanceTrainingContext;
  summary: PerformanceSummary;
  metric_definition_ref: string;
  algorithm_version: string;
}
