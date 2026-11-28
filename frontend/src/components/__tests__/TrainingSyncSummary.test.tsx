import { render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import TrainingSyncSummary from '../TrainingSyncSummary';
import { listSyncJobs } from '../../api/sources';

vi.mock('../../api/sources', () => ({
  listSyncJobs: vi.fn(),
}));

const listMock = vi.mocked(listSyncJobs);

const garmin = {
  id: 1,
  source_type: 'garmin_mcp' as const,
  name: 'Garmin 主源',
  implementation: null,
  status: 'connected' as const,
  is_enabled: true,
  schedule_enabled: false,
  last_connected_at: null,
  last_synced_at: null,
  last_sync_result: null,
  credential_hint: null,
};

const job = {
  id: 12,
  data_source_id: 1,
  trigger_type: 'manual',
  status: 'partial',
  fetched: 3,
  created: 3,
  updated: 0,
  merged: 0,
  skipped_duplicate: 0,
  skipped_invalid: 0,
  failed_records: 0,
  started_at: '2026-11-23T02:00:00Z',
  finished_at: '2026-11-23T02:01:00Z',
  error_code: 'TRAINING_METRICS_PARTIAL',
  error_message: null,
  training_metrics: {
    executed: true,
    status: 'failed',
    reason: null,
    start_date: '2026-10-27',
    end_date: '2026-11-23',
    window_days: 28,
    fetched_days: 0,
    days_with_data: 0,
    created: 0,
    updated: 0,
    duplicate: 0,
    rejected: 0,
    failed: 0,
    error_code: 'HTTP_500',
    error_message: 'Garmin MCP 500',
    last_synced_at: '2026-11-23T02:01:00Z',
  },
};

beforeEach(() => vi.clearAllMocks());

const renderSummary = (sources = [garmin], refreshKey = 0) =>
  render(
    <TrainingSyncSummary
      sources={sources}
      sourcesLoading={false}
      sourcesError={null}
      timeZone="Asia/Shanghai"
      timeZoneReady
      onRetry={() => {}}
      refreshKey={refreshKey}
    />,
  );

describe('TrainingSyncSummary', () => {
  it('同时展示整体状态、活动结果与训练指标子任务', async () => {
    listMock.mockResolvedValue({ items: [job], total: 1 });
    renderSummary();
    await waitFor(() => expect(screen.getByText('Garmin 主源')).toBeInTheDocument());
    expect(screen.getByText('部分成功')).toBeInTheDocument();
    expect(screen.getByText(/活动：获取 3 \/ 新增 3/)).toBeInTheDocument();
    expect(screen.getByText(/训练指标：failed/)).toBeInTheDocument();
    expect(screen.getByText(/窗口 2026-10-27～2026-11-23/)).toBeInTheDocument();
    expect(screen.getByText(/有数据 0 天/)).toBeInTheDocument();
    expect(screen.getByText(/原因 Garmin MCP 500/)).toBeInTheDocument();
    expect(screen.getByText(/TRAINING_METRICS_PARTIAL/).closest('details')).not.toHaveAttribute('open');
  });

  it('没有训练指标结果时仍展示活动结果，不伪造训练成功', async () => {
    listMock.mockResolvedValue({ items: [{ ...job, training_metrics: null }], total: 1 });
    renderSummary();
    await waitFor(() => expect(screen.getByText('Garmin 主源')).toBeInTheDocument());
    expect(screen.getByText('训练指标：未执行或未返回')).toBeInTheDocument();
    expect(screen.queryByText(/训练指标：succeeded/)).not.toBeInTheDocument();
  });

  it('没有任务时显示空态，不使用示例数据', async () => {
    listMock.mockResolvedValue({ items: [], total: 0 });
    renderSummary();
    await waitFor(() => expect(screen.getByText('暂无同步记录')).toBeInTheDocument());
  });

  it('refreshKey 变化后重新读取最近任务', async () => {
    listMock.mockResolvedValue({ items: [job], total: 1 });
    const { rerender } = renderSummary([garmin], 0);
    await waitFor(() => expect(listMock).toHaveBeenCalledTimes(1));

    rerender(
      <TrainingSyncSummary
        sources={[garmin]}
        sourcesLoading={false}
        sourcesError={null}
        timeZone="Asia/Shanghai"
        timeZoneReady
        onRetry={() => {}}
        refreshKey={1}
      />,
    );

    await waitFor(() => expect(listMock).toHaveBeenCalledTimes(2));
  });
});
