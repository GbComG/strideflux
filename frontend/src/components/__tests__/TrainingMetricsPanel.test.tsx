import { render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import TrainingMetricsPanel from '../TrainingMetricsPanel';
import { getTrainingLoad, getTrainingStatus } from '../../api/trainingMetrics';
import { ApiError } from '../../api/client';

vi.mock('../../charts/EChart', () => ({
  default: ({ ariaLabel }: { ariaLabel?: string }) => (
    <div data-testid="training-chart" aria-label={ariaLabel} />
  ),
}));

vi.mock('../../api/trainingMetrics', () => ({
  getTrainingLoad: vi.fn(),
  getTrainingStatus: vi.fn(),
}));

const loadMock = vi.mocked(getTrainingLoad);
const statusMock = vi.mocked(getTrainingStatus);

const units = {
  acute_load: null,
  chronic_load: null,
  load_ratio: null,
  acwr_percent: 'pct',
};

const loadFixture = {
  status: 'ok' as const,
  start_date: '2026-10-27',
  end_date: '2026-11-23',
  source_type: 'garmin_mcp',
  data_source_id: 1,
  days: [
    {
      date: '2026-11-19',
      source_type: 'garmin_mcp',
      data_source_id: 1,
      acute_load: 400,
      chronic_load: 500,
      load_ratio: 0.8,
      acwr_status: 'LOW',
      acwr_percent: 29,
      optimal_chronic_load_min: 467.2,
      optimal_chronic_load_max: 876,
      units,
      missing_fields: [],
      fetched_at: '2026-11-23T02:00:00Z',
    },
    {
      date: '2026-11-20',
      source_type: 'garmin_mcp',
      data_source_id: 1,
      acute_load: 433,
      chronic_load: 584,
      load_ratio: 0.74,
      acwr_status: 'LOW',
      acwr_percent: 29,
      optimal_chronic_load_min: 467.2,
      optimal_chronic_load_max: 876,
      units,
      missing_fields: [],
      fetched_at: '2026-11-23T02:00:00Z',
    },
  ],
  missing_reason: null,
};

const statusFixture = {
  status: 'ok' as const,
  date: '2026-11-23',
  source_type: 'garmin_mcp',
  data_source_id: 1,
  value: {
    date: '2026-11-20',
    source_type: 'garmin_mcp',
    data_source_id: 1,
    raw_status_code: 4,
    raw_status_name: 'MAINTAINING_6',
    feedback: 'MAINTAINING_6',
    missing_fields: [],
    fetched_at: '2026-11-23T02:00:00Z',
  },
  missing_reason: null,
};

beforeEach(() => {
  vi.clearAllMocks();
});

const renderPanel = () =>
  render(<TrainingMetricsPanel timeZone="Asia/Shanghai" timeZoneReady />);

describe('TrainingMetricsPanel', () => {
  it('优先展示 loading，不把未返回的数据画成 0', () => {
    loadMock.mockReturnValue(new Promise(() => {}));
    statusMock.mockReturnValue(new Promise(() => {}));
    renderPanel();
    expect(screen.getByText('Garmin 训练负荷与状态')).toBeInTheDocument();
    expect(screen.queryByText('训练负荷读取失败')).not.toBeInTheDocument();
    expect(screen.queryByText('暂无 Garmin 训练负荷')).not.toBeInTheDocument();
  });

  it('展示真实 ATL/CTL/ACWR、单位、日期与趋势数据', async () => {
    loadMock.mockResolvedValue(loadFixture);
    statusMock.mockResolvedValue(statusFixture);
    renderPanel();

    await waitFor(() => expect(screen.getByText('433')).toBeInTheDocument());
    expect(screen.getByText('584')).toBeInTheDocument();
    expect(screen.getByText('0.74')).toBeInTheDocument();
    expect(screen.getByText('29')).toBeInTheDocument();
    expect(screen.getAllByText(/Garmin weekly load scale/).length).toBeGreaterThan(0);
    expect(screen.getByText(/数据日期：2026-11-20/)).toBeInTheDocument();
    expect(screen.getAllByText(/来源：garmin_mcp/).length).toBeGreaterThan(0);
    expect(screen.getByTestId('training-chart')).toHaveAttribute(
      'aria-label',
      '最近 28 天 Garmin ATL 与 CTL 趋势',
    );
  });

  it('空数据展示 empty，而不是 0', async () => {
    loadMock.mockResolvedValue({ ...loadFixture, status: 'empty', days: [] });
    statusMock.mockResolvedValue({ ...statusFixture, status: 'empty', value: null });
    renderPanel();
    await waitFor(() => expect(screen.getByText('暂无 Garmin 训练负荷')).toBeInTheDocument());
    expect(screen.queryByText('433')).not.toBeInTheDocument();
  });

  it('部分数据展示 missing_fields，缺失值保持 —', async () => {
    const partial = {
      ...loadFixture,
      status: 'insufficient_data' as const,
      days: [{ ...loadFixture.days[1], acute_load: null, missing_fields: ['acute_load'] }],
    };
    loadMock.mockResolvedValue(partial);
    statusMock.mockResolvedValue({ ...statusFixture, status: 'insufficient_data' });
    renderPanel();
    await waitFor(() => expect(screen.getByText('部分日期字段缺失，仅展示厂商实际返回的值；缺失字段见下方。')).toBeInTheDocument());
    expect(screen.getByText(/缺失字段：acute_load/)).toBeInTheDocument();
  });

  it('接口失败展示错误态，不伪装为空数据', async () => {
    loadMock.mockRejectedValue(new ApiError({ code: 'INTERNAL_ERROR', message: '后端失败' }));
    statusMock.mockResolvedValue(statusFixture);
    renderPanel();
    await waitFor(() => expect(screen.getByText('训练负荷读取失败')).toBeInTheDocument());
    expect(screen.queryByText('暂无 Garmin 训练负荷')).not.toBeInTheDocument();
    expect(screen.queryByText('0')).not.toBeInTheDocument();
  });
});
