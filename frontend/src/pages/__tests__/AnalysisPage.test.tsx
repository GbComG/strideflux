import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import AnalysisPage from '../AnalysisPage';
import { resetUserTimeZoneCache } from '../../hooks/useUserTimeZone';
import { summaryFixture, volumeFixture, noActivitySummaryFixture } from '../../test/fixtures';
import type { AnalysisSummary, AnalysisTrend, AnalysisVolume, VolumeBucket } from '../../api/types';

// 卡片内含 Link（如训练负荷缺少基线时的设置入口），需在 Router 上下文内渲染。
function renderPage() {
  render(
    <MemoryRouter>
      <AnalysisPage />
    </MemoryRouter>,
  );
}

vi.mock('../../api/analysis', () => ({
  getAnalysisSummary: vi.fn(),
  getAnalysisFrequency: vi.fn(),
  getAnalysisDistribution: vi.fn(),
  getAnalysisPersonalBest: vi.fn(),
  getAnalysisVolume: vi.fn(),
  getAnalysisHrZones: vi.fn(),
  getAnalysisPace: vi.fn(),
  getAnalysisPaceHr: vi.fn(),
  getAnalysisHr: vi.fn(),
  getAnalysisStructure: vi.fn(),
  getAnalysisTrend: vi.fn(),
  getAnalysisTrainingLoad: vi.fn(),
  getAnalysisThreshold: vi.fn(),
  getAnalysisRecovery: vi.fn(),
  getAnalysisPerformance: vi.fn(),
}));

vi.mock('../../charts/EChart', () => ({
  default: ({
    ariaLabel,
    empty,
    option,
  }: {
    ariaLabel?: string;
    empty?: boolean;
    option?: { series?: { data: unknown[] }[] };
  }) => <div data-testid="analysis-echart" aria-label={ariaLabel} data-empty={String(Boolean(empty))} data-series={JSON.stringify(option?.series?.[0]?.data)} />,
}));

import {
  getAnalysisHr,
  getAnalysisHrZones,
  getAnalysisPace,
  getAnalysisPaceHr,
  getAnalysisPersonalBest,
  getAnalysisStructure,
  getAnalysisTrend,
  getAnalysisTrainingLoad,
  getAnalysisThreshold,
  getAnalysisRecovery,
  getAnalysisPerformance,
  getAnalysisSummary,
  getAnalysisFrequency,
  getAnalysisDistribution,
  getAnalysisVolume,
} from '../../api/analysis';

const yearSummary: AnalysisSummary = {
  ...summaryFixture,
  range: 'year',
  range_start_local: '2026-01-01T00:00:00+09:00',
  range_end_local: '2026-11-19T00:00:00+09:00',
  as_of_local: '2026-11-19T00:00:00+09:00',
};

const monthSummary: AnalysisSummary = {
  ...summaryFixture,
  range: 'month',
  range_start_local: '2026-11-01T00:00:00+09:00',
  range_end_local: '2026-11-19T00:00:00+09:00',
  as_of_local: '2026-11-19T00:00:00+09:00',
};

const previousSummary: AnalysisSummary = {
  ...summaryFixture,
  range: 'custom',
  range_start_local: '2025-01-01T00:00:00+09:00',
  range_end_local: '2026-01-01T00:00:00+09:00',
  as_of_local: '2026-01-01T00:00:00+09:00',
};

function bucket(label: string, pace: number | null = 360, hr: number | null = 145): VolumeBucket {
  return {
    ...volumeFixture.buckets[0]!,
    bucket: label,
    bucket_start: `${label}T00:00:00+09:00`,
    bucket_end: `${label}T23:59:59+09:00`,
    avg_pace_s_per_km: pace,
    avg_hr: hr,
    avg_hr_exact: hr === null ? null : hr + 0.5,
    hr_coverage: hr === null ? null : 1,
  };
}

const yearVolume: AnalysisVolume = {
  ...volumeFixture,
  range: 'year',
  range_start_local: '2026-01-01T00:00:00+09:00',
  range_end_local: '2026-11-19T00:00:00+09:00',
  group_by: 'month',
  buckets: [bucket('2026-03'), bucket('2026-07')],
};

const monthVolume: AnalysisVolume = {
  ...volumeFixture,
  range: 'month',
  group_by: 'day',
  buckets: [bucket('2026-11-16'), bucket('2026-11-18')],
};

const trendFixture: AnalysisTrend = {
  metric: 'distance', unit: 'm', timezone: 'America/Los_Angeles', includes_simulated: false,
  window_definition: { weeks: 4, alignment: 'local_iso_week_end' },
  points: [
    { start_local: '2026-10-12T00:00:00-07:00', end_local: '2026-11-09T00:00:00-08:00',
      value: 12000, valid_count: 2, method: 'sum', partial: false },
    { start_local: '2026-10-19T00:00:00-07:00', end_local: '2026-11-16T00:00:00-08:00',
      value: null, valid_count: 0, method: 'sum', partial: true },
  ],
  metric_definition_ref: '02 §9', algorithm_version: 'b1-v2',
};

beforeEach(() => {
  vi.mocked(getAnalysisDistribution).mockResolvedValue({
    timezone: 'Asia/Tokyo', range_start: '', range_end: '', includes_simulated: false, sample_size: 0,
    valid_count: 0, bucket_def_version: 'run-distance-v1', buckets: [],
  });
  vi.mocked(getAnalysisPersonalBest).mockResolvedValue({
    scope: 'all', range_start: '2026-01-01T00:00:00Z', range_end: '2026-11-19T00:00:00Z',
    timezone: 'Asia/Tokyo', as_of: '2026-11-19T00:00:00Z', includes_simulated: false,
    activity_types: ['running'], distance_def_version: 'pb-distance-v1',
    tolerance_policy: {
      activity_total: 'max(10 m, 0.1%)', lap_segment: 'max(5 m, 0.05%)',
      exact_threshold_m: 1, estimate: 'duration × distance ÷ activity distance',
    },
    items: [
      { distance_key: '5k', label: '5K', distance_m: 5000, status: 'no_data', best: null, best_estimate: null,
        measured_candidates: 0, estimate_candidates: 0, activity_tolerance_m: 10, lap_tolerance_m: 5, reason_codes: ['NO_DATA'] },
      { distance_key: '10k', label: '10K', distance_m: 10000, status: 'no_data', best: null, best_estimate: null,
        measured_candidates: 0, estimate_candidates: 0, activity_tolerance_m: 10, lap_tolerance_m: 5, reason_codes: ['NO_DATA'] },
      { distance_key: 'half', label: '半程马拉松', distance_m: 21097.5, status: 'no_data', best: null, best_estimate: null,
        measured_candidates: 0, estimate_candidates: 0, activity_tolerance_m: 21.1, lap_tolerance_m: 10.55, reason_codes: ['NO_DATA'] },
      { distance_key: 'full', label: '全程马拉松', distance_m: 42195, status: 'no_data', best: null, best_estimate: null,
        measured_candidates: 0, estimate_candidates: 0, activity_tolerance_m: 42.2, lap_tolerance_m: 21.1, reason_codes: ['NO_DATA'] },
    ],
    sample_size: 0, metric_definition_ref: '02 §9', algorithm_version: 'pb-v1',
  });
  vi.mocked(getAnalysisFrequency).mockResolvedValue({
    timezone: 'Asia/Tokyo', range_start: '', range_end: '', group_by: 'week', activity_type: null,
    includes_simulated: false, activity_count: 0, active_days: 0, days: [], buckets: [],
  });
  vi.mocked(getAnalysisTrend).mockResolvedValue({ ...trendFixture, points: [] });
  vi.mocked(getAnalysisTrainingLoad).mockResolvedValue({
    range: 'year', range_start: '', range_end: '', range_start_local: '', range_end_local: '',
    timezone: 'Asia/Tokyo', as_of: '', as_of_local: '', partial_period: false,
    includes_simulated: false, activity_types: ['running'], zone_model: null, zone_boundaries: [],
    load_model: {
      id: 'edwards_trimp_v1', units: 'AU', zone_weights: { Z1: 1, Z2: 2, Z3: 3, Z4: 4, Z5: 5 },
      stream_coverage_threshold: 0.8, max_stream_gap_s: 60, description: '', reference: '',
    },
    summary: {
      activity_count: 0, computable_count: 0, stream_measured_count: 0, avg_estimate_count: 0,
      uncomputable_count: 0, total_load_au: 0, coverage_ratio: 0, load_complete: false,
      profile_ready: false, missing_reason: '缺少 hr_max', history_start: null, load_history_start: null,
    },
    weeks: [], change: { reference_week_start_local: null, week_over_week_pct: null, four_week_block_pct: null, reason_codes: [] },
    activities: [], activity_items_total: 0, activity_items_truncated: false,
    metric_definition_ref: '02 §9', algorithm_version: 'load-v1',
  });
  vi.mocked(getAnalysisThreshold).mockResolvedValue({
    range: 'year', range_start: '', range_end: '', range_start_local: '', range_end_local: '',
    timezone: 'Asia/Tokyo', as_of: '', as_of_local: '', partial_period: false,
    includes_simulated: false, activity_types: ['running'],
    lthr: {
      available: false, bpm: null, source: null, precision: null, is_lab_measured: false,
      is_device_estimate: false, reason: 'LTHR_NOT_CONFIGURED', note: '尚未配置',
      warnings: [],
    },
    bands: [],
    exposure: {
      measured: { seconds_by_band: {}, total_seconds: 0, activity_count: 0 },
      approximate: { seconds_by_band: {}, total_seconds: 0, activity_count: 0 },
      combined: { seconds_by_band: {}, total_seconds: 0, activity_count: 0, measured_share: 0 },
    },
    summary: {
      activity_count: 0, measured_count: 0, approximate_count: 0, uncomputable_count: 0,
      coverage_ratio: 0, measured_time_share: 0, measured_time_at_or_above_lthr_s: 0,
      approximate_time_at_or_above_lthr_s: 0, combined_time_at_or_above_lthr_s: 0,
      confidence: 'unknown',
    },
    activities: [], activity_items_total: 0, activity_items_truncated: false,
    threshold_pace: { available: false, value_s_per_km: null, source: null, reason: 'THRESHOLD_PACE_NOT_STORED', note: '' },
    device_estimate: { available: false, bpm: null, source: null, reason: 'NO_VENDOR_LTHR_METRIC', note: '' },
    lab_measurement: { available: false, value: null, reason: 'NO_LAB_DATA', note: '' },
    metric_definition_ref: '02 §9', algorithm_version: 'lthr-v1',
  });
  vi.mocked(getAnalysisRecovery).mockResolvedValue({
    range: 'year', range_start: '', range_end: '', range_start_local: '', range_end_local: '',
    timezone: 'Asia/Tokyo', as_of: '', as_of_local: '', partial_period: false,
    status: 'no_data', reason_codes: ['NO_HEALTH_DATA'], warnings: ['HEALTH_INGESTION_NOT_CONNECTED'],
    data_source: 'daily_health', source_count: 0, sources: [], days_with_data: 0, latest_date: null,
    observations_total: 0, observations: [], latest_by_source: [],
    field_availability: [], missing_fields: ['hrv_rmssd_ms', 'sleep_total_s'],
    recovery_score: { available: false, value: null, reason: 'NO_RECOVERY_SCORE_ALGORITHM', note: '' },
    readiness_score: { available: false, value: null, reason: 'NO_READINESS_DATA', note: '' },
    ingestion_conditions: [], metric_definition_ref: '02 §9', algorithm_version: 'recovery-v1',
  });
  vi.mocked(getAnalysisPerformance).mockResolvedValue({
    range: 'year', range_start: '', range_end: '', range_start_local: '', range_end_local: '',
    timezone: 'Asia/Tokyo', as_of: '', as_of_local: '', partial_period: false, includes_simulated: false,
    status: 'no_anchor', reason_codes: ['NO_ACTUAL_PB'], warnings: [],
    model: {
      id: 'runnerdata_performance_power_law_v1', source: 'riegel_1.06', exponent: 1.06,
      fit: null, marathon_min_exponent: 1.1, policy: {}, references: [],
    },
    anchors: [],
    targets: ['5k', '10k', 'half', 'full'].map((key) => ({
      distance_key: key as '5k' | '10k' | 'half' | 'full', label: key, distance_m: 5000,
      status: 'unavailable' as const, actual: null, prediction: null, model_minus_actual_pct: null,
    })),
    current_ability: { available: false, equivalent_5k_s: null, source: null, reason: 'NO_ACTUAL_PB', note: '' },
    all_time_ability: { available: false, equivalent_5k_s: null, source: null, reason: 'NO_ACTUAL_PB', note: '' },
    prior_ability: { available: false, equivalent_5k_s: null, source: null, reason: 'NO_PRIOR_ACTUAL_PB', note: '' },
    change: { available: false, recent_vs_prior_pct: null, direction: null, baseline: null, reason: 'NO_RECENT_ACTUAL_PB', note: '' },
    training_context: {
      available: false, used_in_prediction: false, range: 'year', activity_count: 0,
      total_distance_km: 0, total_load_au: null, load_coverage_ratio: 0, latest_week: null, note: '',
    },
    summary: {
      actual_anchor_count: 0, recent_actual_anchor_count: 0, actual_target_count: 0,
      predicted_target_count: 0, unavailable_target_count: 4, estimated_pb_excluded_count: 0,
      all_time_sample_size: 0, recent_sample_size: 0, model_source: 'riegel_1.06',
    },
    metric_definition_ref: '02 §9', algorithm_version: 'performance-v1',
  });
  vi.mocked(getAnalysisPaceHr).mockResolvedValue({
    range_start: '2026-01-01T00:00:00Z', range_end: '2026-11-19T00:00:00Z',
    timezone: 'Asia/Tokyo', includes_simulated: false, sample_size: 0,
    points: [], metric_definition_ref: '02 §9', algorithm_version: 'b1-v2',
  });
  vi.clearAllMocks();
  resetUserTimeZoneCache();
  vi.mocked(getAnalysisSummary).mockImplementation((params) => {
    if (!params) return Promise.resolve(yearSummary);
    if (params.range === 'custom') return Promise.resolve(previousSummary);
    if (params.range === 'month') return Promise.resolve(monthSummary);
    return Promise.resolve(yearSummary);
  });
  vi.mocked(getAnalysisVolume).mockImplementation((params) => {
    if (!params) return Promise.resolve(yearVolume);
    if (params.range === 'month') return Promise.resolve(monthVolume);
    return Promise.resolve(yearVolume);
  });
  vi.mocked(getAnalysisHrZones).mockResolvedValue({
    model: 'percent_max',
    zones: [
      { zone: 'Z1', lower_bpm: 100, upper_bpm: 120, activity_count: 0, seconds: 0, percent: 0 },
      { zone: 'Z2', lower_bpm: 120, upper_bpm: 140, activity_count: 2, seconds: 5400, percent: 100 },
      { zone: 'Z3', lower_bpm: 140, upper_bpm: 160, activity_count: 0, seconds: 0, percent: 0 },
      { zone: 'Z4', lower_bpm: 160, upper_bpm: 180, activity_count: 0, seconds: 0, percent: 0 },
      { zone: 'Z5', lower_bpm: 180, upper_bpm: 200, activity_count: 0, seconds: 0, percent: 0 },
    ],
    sample_size: 2,
    activity_count: 2,
    unclassified_seconds: 0,
    range: 'month',
    range_start: '2026-11-01T00:00:00Z',
    range_end: '2026-12-01T00:00:00Z',
    timezone: 'Asia/Tokyo',
    as_of: '2026-11-19T00:00:00Z',
    includes_simulated: false,
    activity_types: ['running'],
    metric_definition_ref: '02 §9',
  });
  vi.mocked(getAnalysisPace).mockResolvedValue({
    range: 'year',
    range_start: '2026-01-01T00:00:00Z',
    range_end: '2026-11-19T00:00:00Z',
    range_start_local: '2026-01-01T00:00:00+09:00',
    range_end_local: '2026-11-19T00:00:00+09:00',
    timezone: 'Asia/Tokyo',
    as_of: '2026-11-19T00:00:00Z',
    group_by: 'month',
    partial_period: true,
    points: [
      {
        bucket: '2026-03',
        bucket_start: '2026-03-01T00:00:00Z',
        bucket_end: '2026-03-31T23:59:59Z',
        activity_count: 2,
        total_distance_m: 10000,
        total_duration_s: 3600,
        avg_pace_s_per_km: 360,
        avg_hr: 145,
        status: 'available',
      },
    ],
    sample_size: 2,
    includes_simulated: false,
    activity_types: ['running'],
    metric_definition_ref: '02 §9',
    algorithm_version: 'b1-v2',
  });
  vi.mocked(getAnalysisHr).mockResolvedValue({
    range: 'year',
    range_start: '2026-01-01T00:00:00Z',
    range_end: '2026-11-19T00:00:00Z',
    range_start_local: '2026-01-01T00:00:00+09:00',
    range_end_local: '2026-11-19T00:00:00+09:00',
    timezone: 'Asia/Tokyo',
    as_of: '2026-11-19T00:00:00Z',
    group_by: 'month',
    partial_period: true,
    points: [
      {
        bucket: '2026-03',
        bucket_start: '2026-03-01T00:00:00Z',
        bucket_end: '2026-03-31T23:59:59Z',
        activity_count: 2,
        avg_hr: 145,
        avg_hr_exact: 145.5,
        hr_coverage: 0.8,
        total_duration_s: 3600,
        status: 'available',
      },
    ],
    sample_size: 2,
    includes_simulated: false,
    activity_types: ['running'],
    metric_definition_ref: '02 §9',
    algorithm_version: 'b1-v2',
  });
  vi.mocked(getAnalysisStructure).mockResolvedValue({
    range: 'year',
    range_start: '2026-01-01T00:00:00Z',
    range_end: '2026-11-19T00:00:00Z',
    timezone: 'Asia/Tokyo',
    as_of: '2026-11-19T00:00:00Z',
    items: [
      {
        activity_type: 'running',
        activity_count: 2,
        total_distance_m: 10000,
        total_duration_s: 3600,
        distance_share: 100,
        duration_share: 100,
        avg_pace_s_per_km: 360,
      },
    ],
    sample_size: 2,
    includes_simulated: false,
    metric_definition_ref: '02 §9',
  });
});

describe('B2-T2 AnalysisPage', () => {
  it('默认本年，切换本月时请求 month/day 并保持页面可用', async () => {
    renderPage();
    expect(screen.getByTestId('period-year')).toHaveAttribute('aria-pressed', 'true');

    fireEvent.click(screen.getByTestId('period-month'));

    await waitFor(() => {
      expect(vi.mocked(getAnalysisSummary)).toHaveBeenCalledWith(
        expect.objectContaining({ range: 'month' }),
      );
      expect(vi.mocked(getAnalysisVolume)).toHaveBeenCalledWith(
        expect.objectContaining({ range: 'month', group_by: 'day' }),
      );
    });
    expect(screen.getByTestId('period-month')).toHaveAttribute('aria-pressed', 'true');
    expect(await screen.findByText('本月')).toBeInTheDocument();
  });

  it('切换心率指标后主图和口径卡同步更新', async () => {
    renderPage();
    await screen.findByTestId('analysis-echart');
    fireEvent.click(screen.getByTestId('metric-hr'));

    expect(await screen.findByText('平均心率趋势')).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: /平均心率/ })).toHaveAttribute('aria-checked', 'true');
    expect(screen.getByTestId('analysis-echart')).toHaveAttribute(
      'aria-label',
      expect.stringContaining('平均心率趋势图'),
    );
  });

  it('切换最近 90 天时请求 90d/week，保持页面可用', async () => {
    renderPage();
    await screen.findByTestId('analysis-echart');
    fireEvent.click(screen.getByTestId('period-90d'));

    await waitFor(() => {
      expect(vi.mocked(getAnalysisSummary)).toHaveBeenCalledWith(
        expect.objectContaining({ range: '90d' }),
      );
      expect(vi.mocked(getAnalysisVolume)).toHaveBeenCalledWith(
        expect.objectContaining({ range: '90d', group_by: 'week' }),
      );
    });
    expect(screen.getByTestId('period-90d')).toHaveAttribute('aria-pressed', 'true');
  });

  it('部分周期显示进行中与 as_of，心率指标显示活动级覆盖率', async () => {
    renderPage();
    await screen.findByTestId('analysis-echart');
    expect(screen.getAllByText(/周期进行中/).length).toBeGreaterThan(0);
    expect(screen.getByText(/截至 as_of/)).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('metric-hr'));
    expect(await screen.findByText(/活动级覆盖率 75%/)).toBeInTheDocument();
  });

  it('无活动 Summary 显示空态，不把缺失指标伪装成 0', async () => {
    vi.mocked(getAnalysisSummary).mockResolvedValueOnce(noActivitySummaryFixture);
    vi.mocked(getAnalysisVolume).mockResolvedValueOnce({ ...yearVolume, buckets: [] });
    renderPage();

    expect(await screen.findByText('本周期没有符合统计范围的跑步活动')).toBeInTheDocument();
    expect(screen.queryByText('0.0 km')).not.toBeInTheDocument();
  });

  it('展示上一周期真实摘要的绝对值，不显示变化率', async () => {
    renderPage();
    expect(await screen.findByText('上一自然年')).toBeInTheDocument();
    expect(screen.getByText('上一周期')).toBeInTheDocument();
    expect(screen.queryByText(/\+[0-9.]+%/)).not.toBeInTheDocument();
  });

  it('后端没有配速桶时，配速指标明确不可用而不是生成替代曲线', async () => {
    vi.mocked(getAnalysisVolume).mockResolvedValueOnce({
      ...yearVolume,
      buckets: [bucket('2026-03', null, 145)],
    });
    renderPage();
    await screen.findByTestId('analysis-echart');
    expect(screen.getByTestId('metric-pace')).toBeDisabled();
    expect(screen.getByTestId('metric-pace')).toHaveTextContent('不可用');
  });

  it('进阶视图渲染配速/心率/结构三卡，并按周期请求对应 group_by', async () => {
    renderPage();
    await screen.findByTestId('analysis-echart');

    expect(await screen.findByText('配速明细')).toBeInTheDocument();
    expect(screen.getByText('心率明细')).toBeInTheDocument();
    expect(screen.getByText('训练结构')).toBeInTheDocument();
    // 心率覆盖率不足 100% 时必须显式提示，不能静默当作全量样本。
    expect(screen.getByText('覆盖 80%')).toBeInTheDocument();
    expect(vi.mocked(getAnalysisPace)).toHaveBeenCalledWith(
      expect.objectContaining({ range: 'year', group_by: 'month' }),
    );
    expect(vi.mocked(getAnalysisStructure)).toHaveBeenCalledWith(
      expect.objectContaining({ range: 'year' }),
    );

    fireEvent.click(screen.getByTestId('period-90d'));
    await waitFor(() => {
      expect(vi.mocked(getAnalysisPace)).toHaveBeenCalledWith(
        expect.objectContaining({ range: '90d', group_by: 'week' }),
      );
      expect(vi.mocked(getAnalysisHr)).toHaveBeenCalledWith(
        expect.objectContaining({ range: '90d', group_by: 'week' }),
      );
    });
  });

  it('近 12 个月将同一个 custom 范围用于月桶与滚动趋势', async () => {
    renderPage();
    await screen.findByTestId('analysis-echart');
    fireEvent.click(screen.getByTestId('period-12m'));

    await waitFor(() => {
      expect(vi.mocked(getAnalysisSummary)).toHaveBeenCalledWith(
        expect.objectContaining({ range: 'custom' }),
      );
      expect(vi.mocked(getAnalysisVolume)).toHaveBeenCalledWith(
        expect.objectContaining({ range: 'custom', group_by: 'month' }),
      );
    });
    const call = vi.mocked(getAnalysisVolume).mock.calls.at(-1)?.[0];
    expect(call?.start).toBeTruthy();
    expect(call?.end).toBeTruthy();
    expect(getAnalysisTrend).toHaveBeenLastCalledWith({ range: 'custom', start: call?.start,
      end: call?.end, as_of: call?.as_of, include_simulated: false, window: '4w', metric: 'distance' });
    expect(screen.getByTestId('period-12m')).toHaveAttribute('aria-pressed', 'true');
  });

  it('滚动窗口和指标切换时清除旧曲线并只展示当前响应', async () => {
    let finishOld: (value: AnalysisTrend) => void = () => undefined;
    vi.mocked(getAnalysisTrend).mockResolvedValueOnce(trendFixture)
      .mockImplementationOnce(() => new Promise<AnalysisTrend>((resolve) => { finishOld = resolve; }))
      .mockResolvedValueOnce({ ...trendFixture, points: [] })
      .mockRejectedValueOnce(new Error('trend failed'))
      .mockResolvedValueOnce({ ...trendFixture, metric: 'hr', unit: 'bpm', points: [
        { ...trendFixture.points[0], method: 'duration_weighted', value: 144.75 },
      ] });
    renderPage();
    const chart = await screen.findByLabelText('滚动跑量趋势图，时区 America/Los_Angeles');
    expect(chart).toHaveAttribute('data-series', '[12,null]');
    expect(screen.getByText('2026-11-09 00:00')).toBeInTheDocument();
    const window = screen.getByLabelText('滚动窗口');
    fireEvent.change(window, { target: { value: '8w' } });
    expect(screen.getByRole('status', { name: '正在读取滚动趋势' })).toBeVisible();
    expect(screen.queryByLabelText('滚动跑量趋势图，时区 America/Los_Angeles')).toBeNull();
    fireEvent.change(window, { target: { value: '12w' } });
    await screen.findByText('所选区间没有此指标的滚动趋势数据');
    finishOld(trendFixture);
    const metric = screen.getByLabelText('滚动指标');
    fireEvent.change(metric, { target: { value: 'hr' } });
    const title = await screen.findByText('滚动趋势读取失败');
    const card = title.closest('section');
    if (!card) throw new Error('Missing trend card');
    fireEvent.click(within(card).getByRole('button', { name: /重试/ }));
    expect(await screen.findByLabelText('滚动时长加权心率趋势图，时区 America/Los_Angeles')).toHaveAttribute('data-series', '[144.75]');
    expect(getAnalysisTrend).toHaveBeenLastCalledWith(expect.objectContaining({ window: '12w', metric: 'hr', range: 'year' }));
  });

  it('使用后端有效活动直接绘制配速心率散点', async () => {
    vi.mocked(getAnalysisPaceHr).mockResolvedValueOnce({
      range_start: '2026-01-01T00:00:00Z', range_end: '2026-11-19T00:00:00Z',
      timezone: 'Asia/Tokyo', includes_simulated: false, sample_size: 2,
      points: [{ activity_id: 7, activity_type: 'running', started_at: '2026-11-10T20:00:00Z',
        pace_s_per_km: 321.5, avg_hr: 148 }],
      metric_definition_ref: '02 §9', algorithm_version: 'b1-v2',
    });
    renderPage();
    expect(await screen.findByLabelText('活动配速与平均心率散点图'))
      .toHaveAttribute('data-series', '[[321.5,148,"2026-11-10T20:00:00Z"]]');
    expect(getAnalysisPaceHr).toHaveBeenCalledWith(expect.objectContaining({
      range: 'year', include_simulated: false,
    }));
  });

  it('距离分布使用 API 返回的桶，不从活动列表自行划分', async () => {
    vi.mocked(getAnalysisDistribution).mockResolvedValueOnce({
      timezone: 'Asia/Tokyo', range_start: '', range_end: '', includes_simulated: false, sample_size: 4,
      valid_count: 3, bucket_def_version: 'run-distance-v1', buckets: [
        { lower_m: 0, upper_m: 5000, activity_count: 2, total_distance_m: 9500 },
        { lower_m: 5000, upper_m: 10000, activity_count: 0, total_distance_m: 0 },
        { lower_m: 10000, upper_m: null, activity_count: 1, total_distance_m: 11000 },
      ],
    });
    renderPage();
    expect(await screen.findByLabelText('跑步距离分布图')).toHaveAttribute('data-series', '[2,0,1]');
  });

  it('个人最佳固定按全历史请求，不随周期切换变成区间统计', async () => {
    renderPage();
    await screen.findByTestId('analysis-echart');
    expect(getAnalysisPersonalBest).toHaveBeenCalledWith(
      expect.objectContaining({ scope: 'all', include_simulated: false }),
    );
    fireEvent.click(screen.getByTestId('period-month'));
    await waitFor(() => {
      expect(vi.mocked(getAnalysisVolume)).toHaveBeenCalledWith(
        expect.objectContaining({ range: 'month' }),
      );
    });
    expect(vi.mocked(getAnalysisPersonalBest)).toHaveBeenCalledTimes(1);
  });

  it('Summary 请求失败时显示收敛错误，不崩溃也不展示旧数据', async () => {
    vi.mocked(getAnalysisSummary).mockRejectedValueOnce(new Error('summary unavailable'));
    renderPage();

    expect(await screen.findByText('分析摘要读取失败')).toBeInTheDocument();
    expect(screen.queryByTestId('analysis-echart')).not.toBeInTheDocument();
  });
});
