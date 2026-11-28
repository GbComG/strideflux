import { act, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { getAnalysisRecovery } from '../../../api/analysis';
import type { RecoveryAnalysis } from '../../../api/types';
import RecoveryCard from '../RecoveryCard';
import { resetLocaleForTests, setLocale } from '../../../i18n';

vi.mock('../../../api/analysis', () => ({
  getAnalysisRecovery: vi.fn(),
}));

const noData: RecoveryAnalysis = {
  range: '90d', range_start: '', range_end: '', range_start_local: '', range_end_local: '',
  timezone: 'Asia/Tokyo', as_of: '', as_of_local: '', partial_period: false,
  status: 'no_data', reason_codes: ['NO_HEALTH_DATA'], warnings: ['NO_SYNCED_HEALTH_DATA'],
  data_source: 'daily_health', source_count: 0, sources: [], days_with_data: 0, latest_date: null,
  observations_total: 0, observations: [], latest_by_source: [],
  field_availability: [], missing_fields: ['hrv_rmssd_ms', 'sleep_total_s', 'training_readiness'],
  recovery_score: { available: false, value: null, reason: 'NO_RECOVERY_SCORE_ALGORITHM', note: '不自算' },
  readiness_score: { available: false, value: null, reason: 'NO_READINESS_DATA', note: '不自算' },
  ingestion_conditions: ['适配器新增健康数据工具'], metric_definition_ref: '02 §9', algorithm_version: 'recovery-v1',
};

const withData: RecoveryAnalysis = {
  ...noData,
  status: 'ok', reason_codes: [], warnings: [], source_count: 2, sources: ['coros', 'garmin'],
  days_with_data: 2, latest_date: '2026-11-21', observations_total: 2,
  latest_by_source: [
    {
      local_date: '2026-11-21', source_type: 'garmin', resting_hr: 49, hrv_rmssd_ms: 48.8,
      hrv_status: 'balanced', sleep_total_s: 27000, sleep_score: 82, sleep_deep_s: null,
      sleep_shallow_s: null, sleep_rem_s: null, sleep_awake_s: null, sleep_efficiency: 0.91,
      respiration_brpm: null, spo2_pct: null, stress_avg: null, training_readiness: 76,
      recovery_time_s: null,
    },
    {
      local_date: '2026-11-21', source_type: 'coros', resting_hr: 50, hrv_rmssd_ms: 46.1,
      hrv_status: null, sleep_total_s: 25000, sleep_score: null, sleep_deep_s: null,
      sleep_shallow_s: null, sleep_rem_s: null, sleep_awake_s: null, sleep_efficiency: null,
      respiration_brpm: null, spo2_pct: null, stress_avg: null, training_readiness: null,
      recovery_time_s: null,
    },
  ],
  missing_fields: ['spo2_pct', 'stress_avg'],
};

describe('RecoveryCard', () => {
  beforeEach(() => { vi.clearAllMocks(); resetLocaleForTests(); });

  it('explains missing ingestion instead of inventing a score', async () => {
    vi.mocked(getAnalysisRecovery).mockResolvedValue(noData);
    render(<RecoveryCard query={{ range: '90d' }} />);
    expect(await screen.findByText('所选范围内暂无已同步的睡眠或 HRV')).toBeInTheDocument();
    expect(screen.getByText(/HRV（RMSSD）、睡眠时长、训练准备度/)).toBeInTheDocument();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
  });

  it('shows vendor values per source without merging', async () => {
    vi.mocked(getAnalysisRecovery).mockResolvedValue(withData);
    render(<RecoveryCard query={{ range: '90d' }} />);
    expect(await screen.findByText('Garmin')).toBeInTheDocument();
    expect(screen.getByText('COROS')).toBeInTheDocument();
    expect(screen.getByText('48.8 ms · balanced')).toBeInTheDocument();
    expect(screen.getByText('49 bpm')).toBeInTheDocument();
    expect(screen.getByText('7h 30m')).toBeInTheDocument();
    expect(screen.getByText('76')).toBeInTheDocument();
    expect(screen.getByText(/厂商直供 · 未重算/)).toBeInTheDocument();
  });
});


it('shows main sleep stages and native HRV status in both languages', async () => {
  resetLocaleForTests();
  vi.mocked(getAnalysisRecovery).mockResolvedValue({
    ...withData,
    observations: [
      { ...withData.latest_by_source[0], source_type: 'garmin_mcp', hrv_rmssd_ms: null,
        hrv_nightly_ms: 0, hrv_status: 'UNBALANCED', sleep_deep_s: 3600, sleep_awake_s: 0 },
      { ...withData.latest_by_source[1], source_type: 'coros_mcp', hrv_nightly_ms: 48,
        hrv_status: 'Below normal', sleep_stage_ratios_pct: { deep: 25 } },
    ],
  });
  render(<RecoveryCard query={{ range: '90d' }} />);
  expect(await screen.findByText('深睡 25%')).toBeInTheDocument();
  expect(screen.getByText('清醒 0s')).toBeInTheDocument();
  expect(screen.getByText('0 ms · UNBALANCED')).toBeInTheDocument();
  expect(screen.getByText('48 ms · Below normal')).toBeInTheDocument();
  act(() => setLocale('en-US'));
  expect(await screen.findByText('Deep 25%')).toBeInTheDocument();
  expect(screen.getByText('Sleep stages')).toBeInTheDocument();
  expect(screen.getByText('48 ms · Below normal')).toBeInTheDocument();
  expect(screen.queryByText(/Body Battery/)).not.toBeInTheDocument();
  resetLocaleForTests();
});
