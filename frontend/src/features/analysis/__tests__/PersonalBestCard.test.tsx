import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import PersonalBestCard, { formatPersonalBestTime } from '../PersonalBestCard';
import type { AnalysisPersonalBest, PersonalBestRecord } from '../../../api/types';

function record(overrides: Partial<PersonalBestRecord> = {}): PersonalBestRecord {
  return {
    basis: 'activity_total', precision: 'exact', time_s: 1205, pace_s_per_km: 241,
    activity_id: 42, activity_type: 'running', started_at: '2026-11-01T00:30:00Z',
    activity_distance_m: 5000, activity_duration_s: 1205, covered_distance_m: 5000,
    overshoot_m: 0, lap_index_start: null, lap_index_end: null, tolerance_m: 10,
    duration_source: 'elapsed', ...overrides,
  };
}

function body(overrides: Partial<AnalysisPersonalBest> = {}): AnalysisPersonalBest {
  return {
    scope: 'all', range_start: '2025-01-01T00:00:00Z', range_end: '2026-11-25T00:00:00Z',
    timezone: 'Asia/Tokyo', as_of: '2026-11-25T00:00:00Z', includes_simulated: false,
    activity_types: ['running'], distance_def_version: 'pb-distance-v1',
    tolerance_policy: {
      activity_total: 'max(10 m, 0.1%)', lap_segment: 'max(5 m, 0.05%)',
      exact_threshold_m: 1, estimate: 'duration × distance ÷ activity distance',
    },
    items: [
      { distance_key: '5k', label: '5K', distance_m: 5000, status: 'available', best: record(),
        best_estimate: record({ basis: 'average_pace_scaled', precision: 'estimate', time_s: 1210 }),
        measured_candidates: 1, estimate_candidates: 1, activity_tolerance_m: 10, lap_tolerance_m: 5, reason_codes: [] },
      { distance_key: '10k', label: '10K', distance_m: 10000, status: 'estimated_only', best: null,
        best_estimate: record({ basis: 'average_pace_scaled', precision: 'estimate', time_s: 2530, activity_distance_m: 12000 }),
        measured_candidates: 0, estimate_candidates: 1, activity_tolerance_m: 10, lap_tolerance_m: 5, reason_codes: ['NO_MEASURED_RESULT'] },
      { distance_key: 'half', label: '半程马拉松', distance_m: 21097.5, status: 'no_data', best: null, best_estimate: null,
        measured_candidates: 0, estimate_candidates: 0, activity_tolerance_m: 21.1, lap_tolerance_m: 10.55, reason_codes: ['NO_DATA'] },
      { distance_key: 'full', label: '全程马拉松', distance_m: 42195, status: 'no_data', best: null, best_estimate: null,
        measured_candidates: 0, estimate_candidates: 0, activity_tolerance_m: 42.2, lap_tolerance_m: 21.1, reason_codes: ['NO_DATA'] },
    ],
    sample_size: 3, metric_definition_ref: '02 §9', algorithm_version: 'pb-v1', ...overrides,
  };
}

afterEach(() => vi.unstubAllGlobals());

it('formats sub-hour and multi-hour results', () => {
  expect(formatPersonalBestTime(1205)).toBe('20:05');
  expect(formatPersonalBestTime(4350)).toBe('1:12:30');
});

it('shows measured PB with source activity link and keeps estimates separate', async () => {
  const transport = vi.fn(async (input: string) => {
    const url = new URL(input, 'http://localhost');
    expect(url.pathname).toContain('/analysis/personal-best');
    expect(Object.fromEntries(url.searchParams)).toEqual({
      scope: 'all', as_of: '2026-11-25T00:00:00Z', include_simulated: 'false',
    });
    return Response.json(body());
  });
  vi.stubGlobal('fetch', transport);
  render(<MemoryRouter><PersonalBestCard asOf="2026-11-25T00:00:00Z" /></MemoryRouter>);

  const row = await screen.findByRole('row', { name: /5K/ });
  expect(within(row).getByText('20:05')).toBeVisible();
  expect(within(row).getByText('4:01 /km')).toBeVisible();
  expect(within(row).getByRole('link', { name: '2026-11-01 09:30' })).toHaveAttribute('href', '/activities/42');
  expect(within(row).getByText('活动总距离')).toBeVisible();
  expect(within(row).getByText('精确距离')).toBeVisible();
  // 估算慢于实测成绩时不打扰主成绩，10K 行必须明确标注“仅有参考估算”。
  const ten = screen.getByRole('row', { name: /10K/ });
  expect(within(ten).getByText('暂无实测成绩')).toBeVisible();
  expect(within(ten).getByText(/参考 42:10/)).toBeVisible();
});

it('renders insufficient-data rows without fabricating a result', async () => {
  const transport = vi.fn(async () => Response.json(body({
    sample_size: 0,
    items: body().items.map((item) => ({
      ...item, status: 'no_data' as const, best: null, best_estimate: null,
      measured_candidates: 0, estimate_candidates: 0, reason_codes: ['NO_DATA'],
    })),
  })));
  vi.stubGlobal('fetch', transport);
  render(<MemoryRouter><PersonalBestCard asOf="2026-11-25T00:00:00Z" /></MemoryRouter>);

  expect(await screen.findByText(/全历史还没有跑步活动/)).toBeVisible();
  expect(screen.getAllByText('暂无实测成绩')).toHaveLength(4);
  expect(screen.queryByRole('link')).toBeNull();
});

it('shows a converged error and retries', async () => {
  const transport = vi.fn()
    .mockRejectedValueOnce(new Error('pb unavailable'))
    .mockResolvedValueOnce(Response.json(body()));
  vi.stubGlobal('fetch', transport);
  render(<MemoryRouter><PersonalBestCard asOf="2026-11-25T00:00:00Z" /></MemoryRouter>);

  expect(await screen.findByText('个人最佳读取失败')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: '重试' }));
  expect(await screen.findByText('20:05')).toBeVisible();
});
