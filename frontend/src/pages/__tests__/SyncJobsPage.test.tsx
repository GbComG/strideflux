import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import SyncJobsPage from '../SyncJobsPage';
import type { DataSource } from '../../api/types';
import type { SyncJob, SyncJobList } from '../../api/sources';

vi.mock('../../api/sources', () => ({
  listSources: vi.fn(),
  listSyncJobs: vi.fn(),
  listSyncLogs: vi.fn(),
}));

vi.mock('../../hooks/useUserTimeZone', () => ({
  useUserTimeZone: () => ({
    status: 'ready',
    timeZone: 'Asia/Tokyo',
    fallback: false,
    error: null,
  }),
}));

import { listSources, listSyncJobs, listSyncLogs } from '../../api/sources';

const sources: DataSource[] = [
  {
    id: 1,
    source_type: 'coros_mcp',
    name: 'COROS 手表',
    implementation: null,
    status: 'connected',
    is_enabled: true,
    schedule_enabled: false,
    last_connected_at: null,
    last_synced_at: null,
    last_sync_result: null,
    credential_hint: '****',
  },
  {
    id: 2,
    source_type: 'garmin_mcp',
    name: 'Garmin 设备',
    implementation: null,
    status: 'configured',
    is_enabled: true,
    schedule_enabled: false,
    last_connected_at: null,
    last_synced_at: null,
    last_sync_result: null,
    credential_hint: null,
  },
];

function job(id: number, sourceId: number, startedAt: string): SyncJob {
  return {
    id,
    data_source_id: sourceId,
    trigger_type: 'manual',
    status: 'success',
    fetched: 10,
    created: 10,
    updated: 0,
    merged: 0,
    skipped_duplicate: 0,
    skipped_invalid: 0,
    failed_records: 0,
    started_at: startedAt,
    finished_at: startedAt,
    error_code: null,
    error_message: null,
  };
}

function jobList(items: SyncJob[]): SyncJobList {
  return { items, total: items.length };
}

function renderPage() {
  return render(<SyncJobsPage />);
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe('SyncJobsPage 多数据源任务聚合', () => {
  it('并行拉取全部数据源任务，按开始时间倒序并标注来源', async () => {
    vi.mocked(listSources).mockResolvedValue({ items: sources, total: 2 });
    vi.mocked(listSyncJobs).mockImplementation((sourceId) => {
      if (sourceId === 1) {
        return Promise.resolve(
          jobList([job(101, 1, '2026-11-19T10:00:00Z'), job(102, 1, '2026-11-20T09:00:00Z')]),
        );
      }
      const failed = {
        ...job(201, 2, '2026-11-18T10:00:00Z'),
        status: 'sync_failed',
        failed_records: 3,
        error_code: 'TIMEOUT',
        error_message: '连接超时：未在超时时间内收到响应',
      };
      return Promise.resolve(jobList([failed]));
    });
    vi.mocked(listSyncLogs).mockResolvedValue({ items: [], total: 0 });

    renderPage();

    await waitFor(() => {
      expect(listSyncJobs).toHaveBeenCalledWith(1, 20);
      expect(listSyncJobs).toHaveBeenCalledWith(2, 20);
    });

    expect(await screen.findByRole('button', { name: /#102/ })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /#101/ })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /#201/ })).toBeInTheDocument();

    // 倒序：最新的 102 在最前，201 在最后。
    const row102 = screen.getByRole('button', { name: /#102/ }).closest('tr');
    const row201 = screen.getByRole('button', { name: /#201/ }).closest('tr');
    expect(row102 && row201 && row102.compareDocumentPosition(row201)).toBe(
      Node.DOCUMENT_POSITION_FOLLOWING,
    );

    expect(screen.getAllByText('COROS 手表')).toHaveLength(2);
    expect(screen.getByText('Garmin 设备')).toBeInTheDocument();
    expect(screen.getByText('同步未完成，请查看详细原因。')).toBeInTheDocument();
    expect(screen.queryByText(/连接超时：未在超时时间内收到响应/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /#201/ }));
    expect(screen.getByText(/连接超时：未在超时时间内收到响应/)).toBeInTheDocument();
  });

  it('展开任务行按需拉取事件日志，收起后再次展开不重复请求', async () => {
    vi.mocked(listSources).mockResolvedValue({ items: [sources[0]], total: 1 });
    vi.mocked(listSyncJobs).mockResolvedValue(jobList([job(101, 1, '2026-11-19T10:00:00Z')]));
    vi.mocked(listSyncLogs).mockResolvedValue({
      items: [
        {
          id: 1,
          sync_job_id: 101,
          level: 'info',
          event_type: 'fetched',
          code: null,
          message: '读取 10 条记录',
          created_at: '2026-11-19T10:01:00Z',
        },
        {
          id: 2,
          sync_job_id: 101,
          level: 'warning',
          event_type: 'skipped',
          code: 'DUP',
          message: '跳过重复 2 条',
          created_at: '2026-11-19T10:02:00Z',
        },
      ],
      total: 2,
    });

    renderPage();
    const toggle = await screen.findByRole('button', { name: /#101/ });
    fireEvent.click(toggle);

    await waitFor(() => {
      expect(listSyncLogs).toHaveBeenCalledWith(1, 101);
    });
    expect(await screen.findByText('读取 10 条记录')).toBeInTheDocument();
    expect(screen.getByText('DUP')).toBeInTheDocument();

    // 收起后再次展开：日志已缓存，不重复请求。
    fireEvent.click(screen.getByRole('button', { name: /#101/ }));
    fireEvent.click(screen.getByRole('button', { name: /#101/ }));
    expect(listSyncLogs).toHaveBeenCalledTimes(1);
  });

  it('没有数据源时走空态，不请求任务列表', async () => {
    vi.mocked(listSources).mockResolvedValue({ items: [], total: 0 });
    renderPage();

    expect(await screen.findByText('尚未配置数据源')).toBeInTheDocument();
    expect(listSyncJobs).not.toHaveBeenCalled();
  });
});
