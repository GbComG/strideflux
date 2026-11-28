import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import PerformanceCard, { formatPerformanceTime } from '../PerformanceCard';
import type { AnalysisPerformance, PerformancePrediction, PerformanceTarget } from '../../../api/types';

function prediction(overrides: Partial<PerformancePrediction> = {}): PerformancePrediction {
  return {
    time_s: 2500, pace_s_per_km: 250, lower_s: 2450, upper_s: 2580,
    lower_margin_pct: 2, upper_margin_pct: 3.2, anchor_count: 1,
    anchor_distance_keys: ['5k'], spread_pct: 0, confidence: 'medium',
    reason_codes: ['SINGLE_ANCHOR'], ...overrides,
  };
}

function target(
  distance_key: PerformanceTarget['distance_key'],
  label: string,
  overrides: Partial<PerformanceTarget> = {},
): PerformanceTarget {
  return {
    distance_key, label, distance_m: 5000, status: 'predicted', actual: null,
    prediction: prediction(), model_minus_actual_pct: null, ...overrides,
  };
}

function body(overrides: Partial<AnalysisPerformance> = {}): AnalysisPerformance {
  return {
    range: '90d', range_start: '2026-08-26T00:00:00Z', range_end: '2026-11-25T00:00:00Z',
    range_start_local: '2026-08-26T09:00:00+09:00', range_end_local: '2026-11-25T09:00:00+09:00',
    timezone: 'Asia/Tokyo', as_of: '2026-11-25T00:00:00Z', as_of_local: '2026-11-25T09:00:00+09:00',
    partial_period: false, includes_simulated: false,
    status: 'ok', reason_codes: [], warnings: ['PREDICTIONS_NOT_RACE_RESULTS', 'ESTIMATED_PB_EXCLUDED'],
    model: {
      id: 'runnerdata_performance_power_law_v1', source: 'riegel_1.06', exponent: 1.06,
      fit: null, marathon_min_exponent: 1.1, policy: { formula: 'T2 = T1 × (D2/D1)^k' }, references: ['Riegel 1981'],
    },
    anchors: [{
      distance_key: '5k', label: '5K', distance_m: 5000, time_s: 1200, pace_s_per_km: 240,
      started_at: '2026-10-01T00:00:00Z', activity_id: 42, basis: 'activity_total', precision: 'exact',
    }],
    targets: [
      target('5k', '5K', {
        distance_m: 5000, status: 'actual',
        actual: { time_s: 1200, pace_s_per_km: 240, started_at: '2026-10-01T00:00:00Z', activity_id: 42, basis: 'activity_total', precision: 'exact' },
        prediction: prediction({ time_s: 1201 }),
        model_minus_actual_pct: 0.1,
      }),
      target('10k', '10K', { distance_m: 10000 }),
      target('half', '半马', { distance_m: 21097.5, status: 'predicted', prediction: prediction({ time_s: 5500, confidence: 'medium' }) }),
      target('full', '全马', { distance_m: 42195, status: 'predicted', prediction: prediction({ time_s: 12500, confidence: 'low', reason_codes: ['MARATHON_ENDURANCE_UNKNOWN'] }) }),
    ],
    current_ability: {
      available: true, equivalent_5k_s: 1200,
      source: { distance_key: '5k', time_s: 1200, started_at: '2026-10-01T00:00:00Z', activity_id: 42, derived: false },
      reason: null, note: '实测 5K',
    },
    all_time_ability: { available: true, equivalent_5k_s: 1200, source: null, reason: null, note: '全历史' },
    prior_ability: {
      available: true, equivalent_5k_s: 1260,
      source: { distance_key: '5k', time_s: 1260, started_at: '2026-06-01T00:00:00Z', activity_id: 7, derived: false },
      reason: null, note: '之前窗口',
    },
    change: {
      available: true, recent_vs_prior_pct: -4.8, direction: 'faster', baseline: 'prior_5k_equivalent', reason: null, note: '负值更快',
    },
    training_context: {
      available: true, used_in_prediction: false, range: '90d', activity_count: 12,
      total_distance_km: 88.5, total_load_au: 430, load_coverage_ratio: 0.8,
      latest_week: null, note: '训练负荷只作背景，不调整预测时间。',
    },
    summary: {
      actual_anchor_count: 1, recent_actual_anchor_count: 1, actual_target_count: 1,
      predicted_target_count: 3, unavailable_target_count: 0, estimated_pb_excluded_count: 2,
      all_time_sample_size: 18, recent_sample_size: 8, model_source: 'riegel_1.06',
    },
    metric_definition_ref: '02 §9 / 跑步能力与成绩预测', algorithm_version: 'performance-v1',
    ...overrides,
  };
}

afterEach(() => vi.unstubAllGlobals());

it('formats times across hour boundary', () => {
  expect(formatPerformanceTime(1200)).toBe('20:00');
  expect(formatPerformanceTime(12500)).toBe('3:28:20');
  expect(formatPerformanceTime(null)).toBe('—');
});

it('separates measured result from prediction and shows model provenance', async () => {
  const transport = vi.fn(async (input: string) => {
    const url = new URL(input, 'http://localhost');
    expect(url.pathname).toContain('/analysis/performance');
    expect(Object.fromEntries(url.searchParams)).toEqual({
      range: '90d', as_of: '2026-11-25T00:00:00Z', include_simulated: 'false',
    });
    return Response.json(body());
  });
  vi.stubGlobal('fetch', transport);
  render(<MemoryRouter><PerformanceCard query={{ range: '90d', as_of: '2026-11-25T00:00:00Z', include_simulated: false }} /></MemoryRouter>);

  expect(await screen.findByText(/实测锚点/)).toBeVisible();
  expect(screen.getByText(/Riegel k=1.06/)).toBeVisible();
  expect(screen.getAllByText('20:00').length).toBeGreaterThan(0);
  expect(screen.getByText(/近期更快/)).toBeVisible();
  expect(screen.getAllByText(/预测不是比赛成绩/).length).toBeGreaterThan(0);
  expect(screen.getByText(/T2 = T1/)).toBeVisible();

  const five = screen.getByRole('row', { name: /5K/ });
  expect(within(five).getByText('实测')).toBeVisible();
  expect(within(five).queryByText('仅预测')).toBeNull();
  const ten = screen.getByRole('row', { name: /10K/ });
  expect(within(ten).getByText('仅预测')).toBeVisible();
  expect(within(ten).getByText(/区间/)).toBeVisible();
});

it('shows no-anchor state without fabricating numbers', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => Response.json(body({
    status: 'no_anchor', anchors: [], summary: { ...body().summary, actual_anchor_count: 0, actual_target_count: 0, predicted_target_count: 0, unavailable_target_count: 4 },
    current_ability: { available: false, equivalent_5k_s: null, source: null, reason: 'NO_ACTUAL_PB', note: '无实测' },
    prior_ability: { available: false, equivalent_5k_s: null, source: null, reason: 'NO_PRIOR_ACTUAL_PB', note: '无实测' },
    change: { available: false, recent_vs_prior_pct: null, direction: null, baseline: null, reason: 'NO_RECENT_ACTUAL_PB', note: '无实测' },
    targets: [
      target('5k', '5K', { distance_m: 5000, status: 'unavailable', prediction: null }),
      target('10k', '10K', { distance_m: 10000, status: 'unavailable', prediction: null }),
      target('half', '半马', { distance_m: 21097.5, status: 'unavailable', prediction: null }),
      target('full', '全马', { distance_m: 42195, status: 'unavailable', prediction: null }),
    ],
    reason_codes: ['NO_ACTUAL_PB'],
  }))));
  render(<MemoryRouter><PerformanceCard query={{ range: '90d' }} /></MemoryRouter>);

  expect(await screen.findByText(/暂无可用于预测的实测成绩/)).toBeVisible();
  expect(screen.queryByText(/20:00/)).toBeNull();
  expect(screen.queryByText(/仅预测/)).toBeNull();
});

it('shows an error and retries', async () => {
  const transport = vi.fn().mockRejectedValueOnce(new Error('perf down')).mockResolvedValueOnce(Response.json(body()));
  vi.stubGlobal('fetch', transport);
  render(<MemoryRouter><PerformanceCard query={{ range: '90d' }} /></MemoryRouter>);

  expect(await screen.findByText('能力评估读取失败')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: '重试' }));
  expect((await screen.findAllByText('20:00')).length).toBeGreaterThan(0);
});
