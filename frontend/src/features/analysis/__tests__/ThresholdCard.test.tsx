import { act, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ThresholdAnalysis } from '../../../api/types';
import ThresholdCard from '../ThresholdCard';
import { resetLocaleForTests, setLocale } from '../../../i18n';

vi.mock('../../../api/analysis', () => ({
  getAnalysisThreshold: vi.fn(),
}));
vi.mock('../../../charts/EChart', () => ({
  default: ({ ariaLabel }: { ariaLabel?: string }) => <div role="img" aria-label={ariaLabel} />,
}));

const availableFixture: ThresholdAnalysis = {
  range: '90d', range_start: '2026-08-25T00:00:00Z', range_end: '2026-11-22T16:00:00Z',
  range_start_local: '2026-08-25T08:00:00+08:00', range_end_local: '2026-11-23T00:00:00+08:00',
  timezone: 'Asia/Shanghai', as_of: '2026-11-22T04:00:00Z', as_of_local: '2026-11-22T12:00:00+08:00',
  partial_period: true, includes_simulated: false, activity_types: ['running'],
  lthr: {
    available: true, bpm: 170, source: 'user_profile_manual', precision: 'user_reported',
    is_lab_measured: false, is_device_estimate: false, reason: null,
    note: '来自系统设置中手动维护的乳酸阈值心率，不是实验室测定或设备估计；修改前请确认测试条件与来源。',
    warnings: [],
  },
  bands: [
    { id: 'lt_80', label: '<80% LTHR', lower_pct: 0, upper_pct: 0.8, lower_bpm: 0, upper_bpm: 136 },
    { id: '80_90', label: '80–90% LTHR', lower_pct: 0.8, upper_pct: 0.9, lower_bpm: 136, upper_bpm: 153 },
    { id: '90_100', label: '90–100% LTHR', lower_pct: 0.9, upper_pct: 1, lower_bpm: 153, upper_bpm: 170 },
    { id: 'ge_100', label: '≥100% LTHR', lower_pct: 1, upper_pct: null, lower_bpm: 170, upper_bpm: null },
  ],
  exposure: {
    measured: { seconds_by_band: { lt_80: 0, '80_90': 0, '90_100': 3600, ge_100: 0 }, total_seconds: 3600, activity_count: 1 },
    approximate: { seconds_by_band: { lt_80: 0, '80_90': 0, '90_100': 0, ge_100: 0 }, total_seconds: 0, activity_count: 0 },
    combined: { seconds_by_band: { lt_80: 0, '80_90': 0, '90_100': 3600, ge_100: 0 }, total_seconds: 3600, activity_count: 1, measured_share: 1 },
  },
  summary: {
    activity_count: 1, measured_count: 1, approximate_count: 0, uncomputable_count: 0,
    coverage_ratio: 1, measured_time_share: 1, measured_time_at_or_above_lthr_s: 3600,
    approximate_time_at_or_above_lthr_s: 0, combined_time_at_or_above_lthr_s: 3600,
    confidence: 'medium',
  },
  activities: [{
    activity_id: 7, activity_type: 'running', started_at: '2026-11-20T00:00:00Z', duration_s: 3600,
    avg_hr: 160, precision: 'measured', stream_coverage: 1, time_at_or_above_lthr_s: 3600,
    max_band: '90_100', reason_codes: [],
  }],
  activity_items_total: 1, activity_items_truncated: false,
  threshold_pace: { available: false, value_s_per_km: null, source: null, reason: 'THRESHOLD_PACE_NOT_STORED', note: '' },
  device_estimate: { available: false, bpm: null, source: null, reason: 'NO_VENDOR_LTHR_METRIC', note: '' },
  lab_measurement: { available: false, value: null, reason: 'NO_LAB_DATA', note: '' },
  metric_definition_ref: '02 §9 / 阈值分析口径', algorithm_version: 'lthr-v1',
};

async function mocked() {
  const { getAnalysisThreshold } = await import('../../../api/analysis');
  return vi.mocked(getAnalysisThreshold);
}

function renderCard() {
  render(
    <MemoryRouter>
      <ThresholdCard query={{ range: '90d' }} />
    </MemoryRouter>,
  );
}

describe('ThresholdCard', () => {
  beforeEach(async () => {
    vi.clearAllMocks();
    (await mocked()).mockResolvedValue(availableFixture);
  });

  it('shows configured LTHR as user-reported and never as lab/device', async () => {
    renderCard();
    expect(await screen.findByText('乳酸阈值（LTHR）')).toBeInTheDocument();
    expect((await screen.findAllByText('170')).length).toBeGreaterThan(0);
    expect(screen.getByText('用户录入 · 非实验室实测')).toBeInTheDocument();
    expect(screen.queryByText(/^实验室实测$/)).toBeNull();
    expect(screen.getByText('不可用 · THRESHOLD_PACE_NOT_STORED')).toBeInTheDocument();
    expect(screen.getByText('不可用 · NO_VENDOR_LTHR_METRIC')).toBeInTheDocument();
    expect(screen.getByText('不可用 · NO_LAB_DATA')).toBeInTheDocument();
  });

  it('labels measured and approximate exposure separately', async () => {
    (await mocked()).mockResolvedValue({
      ...availableFixture,
      summary: { ...availableFixture.summary, measured_count: 1, approximate_count: 1, measured_time_share: 0.5, confidence: 'medium' },
    });
    renderCard();
    expect(await screen.findByText('逐采样实测')).toBeInTheDocument();
    expect(screen.getByText('≥90% LTHR（均心近似）')).toBeInTheDocument();
    expect(screen.getByText('1 / 1')).toBeInTheDocument();
    expect(screen.getByText('50%')).toBeInTheDocument();
  });

  it('shows settings guidance when LTHR is missing', async () => {
    (await mocked()).mockResolvedValue({
      ...availableFixture,
      lthr: { ...availableFixture.lthr, available: false, bpm: null, source: null, precision: null, reason: 'LTHR_NOT_CONFIGURED', note: '尚未配置' },
      bands: [],
    });
    renderCard();
    expect(await screen.findByText('未配置乳酸阈值心率，阈值分析不可用')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: '前往设置维护 hr_lthr' })).toHaveAttribute('href', '/settings');
  });
});


it('shows device threshold heart rate and pace separately even without a manual baseline', async () => {
  resetLocaleForTests();
  (await mocked()).mockResolvedValue({
    ...availableFixture,
    lthr: { ...availableFixture.lthr, available: false, bpm: null },
    vendor_estimates: [
      { source_type: 'garmin_mcp', metric_code: 'threshold.running_hr', value: 168,
        unit: 'bpm', local_date: '2026-11-21', measured_at: null },
      { source_type: 'coros_mcp', metric_code: 'threshold.running_pace', value: 260,
        unit: 's_per_km', local_date: '2026-11-20', measured_at: null },
    ],
  });
  renderCard();
  expect(await screen.findByText('Garmin · 设备阈值估计')).toBeInTheDocument();
  expect(screen.getByText('COROS · 设备阈值估计')).toBeInTheDocument();
  expect(screen.getByText(/168 bpm/)).toBeInTheDocument();
  expect(screen.getByText(/4:20\/km/)).toBeInTheDocument();
  act(() => setLocale('en-US'));
  expect(await screen.findByText('COROS · Device threshold estimate')).toBeInTheDocument();
  expect(screen.getByText(/Threshold pace 4:20\/km/)).toBeInTheDocument();
  resetLocaleForTests();
});
