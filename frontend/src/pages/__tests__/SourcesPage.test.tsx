import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import SourcesPage from '../SourcesPage';
import { ToastProvider } from '../../components/Toast';
import { ApiError, request } from '../../api/client';
import {
  cancelSyncApproval,
  decideSyncApproval,
  getCorosOAuthStatus,
  getSyncApproval,
  listSources,
  listSyncJobs,
  startCorosOAuth,
  testCorosConnection,
  triggerSync,
} from '../../api/sources';
import type { SyncJob } from '../../api/sources';
import { getAnalysisSummary } from '../../api/analysis';

vi.mock('../../api/client', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../api/client')>(),
  request: vi.fn(),
}));

vi.mock('../../api/sources', () => ({
  listSources: vi.fn(),
  listSyncJobs: vi.fn(),
  triggerSync: vi.fn(),
  getSyncApproval: vi.fn(),
  decideSyncApproval: vi.fn(),
  cancelSyncApproval: vi.fn(),
  getCorosOAuthStatus: vi.fn(),
  startCorosOAuth: vi.fn(),
  testCorosConnection: vi.fn(),
  logoutCoros: vi.fn(),
}));

vi.mock('../../api/analysis', () => ({
  getAnalysisSummary: vi.fn(),
}));

// 网络设置卡片自己会发 /sources/coros/network 请求；这里只测 SourcesPage 的编排，
// 所以把它 stub 掉（与 AgentWorkspace 对 TrainingMemoryCard 的处理一致）。
vi.mock('../../features/sources/CorosNetworkSettings', () => ({
  default: () => <div>COROS 网络设置</div>,
}));

const source = {
  id: 1,
  source_type: 'garmin_mcp' as const,
  name: 'Garmin 主源',
  implementation: 'Taxuspt/garmin_mcp',
  status: 'connected' as const,
  is_enabled: true,
  schedule_enabled: false,
  last_connected_at: '2026-11-23T01:00:00Z',
  last_synced_at: null,
  last_sync_result: null,
  credential_hint: null,
};

const succeededJob: SyncJob = {
  id: 12,
  data_source_id: 1,
  trigger_type: 'manual',
  status: 'succeeded',
  fetched: 2,
  created: 2,
  updated: 0,
  merged: 0,
  skipped_duplicate: 0,
  skipped_invalid: 0,
  failed_records: 0,
  started_at: '2026-11-23T02:00:00Z',
  finished_at: '2026-11-23T02:01:00Z',
  error_code: null,
  error_message: null,
  training_metrics: {
    executed: true,
    status: 'succeeded',
    reason: null,
    start_date: '2026-10-27',
    end_date: '2026-11-23',
    window_days: 28,
    fetched_days: 1,
    days_with_data: 1,
    created: 1,
    updated: 0,
    duplicate: 0,
    rejected: 0,
    failed: 0,
    error_code: null,
    error_message: null,
    last_synced_at: '2026-11-23T02:01:00Z',
  },
};

const listSourcesMock = vi.mocked(listSources);
const listSyncJobsMock = vi.mocked(listSyncJobs);
const triggerSyncMock = vi.mocked(triggerSync);
const summaryMock = vi.mocked(getAnalysisSummary);
const corosStatusMock = vi.mocked(getCorosOAuthStatus);

function renderPage() {
  return render(
    <ToastProvider>
      <SourcesPage />
    </ToastProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(getSyncApproval).mockResolvedValue({
    state: 'CONNECTED', challenge: null, request_in_flight: false, dispatched_reads: 0,
  });
  vi.mocked(request).mockResolvedValue({ state: 'not_bundled', bundled: false });
  listSourcesMock.mockResolvedValue({ items: [source], total: 1 });
  listSyncJobsMock.mockResolvedValue({ items: [succeededJob], total: 1 });
  summaryMock.mockResolvedValue({ timezone: 'Asia/Shanghai' } as never);
  corosStatusMock.mockResolvedValue({
    source_id: null,
    authorized: false,
    state: 'not_connected',
    expires_at: null,
    has_refresh_token: false,
    scope: null,
    client_id_configured: false,
  });
});

describe('SourcesPage 手动同步', () => {
  it('点击同步发送一次 POST，并展示后端最终结果', async () => {
    triggerSyncMock.mockResolvedValue(succeededJob);
    renderPage();

    const button = await screen.findByRole('button', { name: '同步' });
    fireEvent.click(button);

    await waitFor(() => expect(triggerSyncMock).toHaveBeenCalledTimes(1));
    expect(triggerSyncMock).toHaveBeenCalledWith(1, expect.objectContaining({ approvalFlowId: expect.any(String) }));
    expect(request).toHaveBeenCalledWith('/desktop/garmin-sidecar', { signal: expect.any(AbortSignal) });
    // 页面还会读取只读能力包授权状态（/sources/capability-grants），这里只统计侧车调用
    expect(vi.mocked(request).mock.calls.filter(([path]) => path === '/desktop/garmin-sidecar')).toHaveLength(1);
    await waitFor(() => expect(screen.getByText(/任务 #12 完成：活动新增 2/)).toBeInTheDocument());
    expect(screen.getByText(/训练指标 1 条新增，1 天有数据/)).toBeInTheDocument();
  });

  it('请求期间显示 Loading 并禁用重复点击', async () => {
    let resolve!: (job: SyncJob) => void;
    triggerSyncMock.mockReturnValue(new Promise<SyncJob>((done) => { resolve = done; }));
    renderPage();

    const button = await screen.findByRole('button', { name: '同步' });
    fireEvent.click(button);

    await waitFor(() => expect(screen.getByRole('button', { name: '处理同步请求…' })).toBeDisabled());

    await act(async () => {
      resolve(succeededJob);
    });
    await waitFor(() => expect(screen.getByRole('button', { name: '同步' })).toBeEnabled());
  });

  it('后端冲突时展示真实错误，不显示成功', async () => {
    triggerSyncMock.mockRejectedValue(new ApiError({
      code: 'CONFLICT',
      message: '当前数据源已有同步任务运行中',
      detail: { reason: 'running_job_conflict' },
      http_status: 409,
    }));
    renderPage();

    fireEvent.click(await screen.findByRole('button', { name: '同步' }));

    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('当前数据源已有同步任务运行中'));
    expect(screen.queryByText(/任务 #12 完成/)).not.toBeInTheDocument();
  });

  it('HTTP 202 但最终 job 失败时展示失败，不显示成功', async () => {
    triggerSyncMock.mockResolvedValue({
      ...succeededJob,
      status: 'failed',
      created: 0,
      training_metrics: null,
      error_code: 'AUTH_REQUIRED',
      error_message: 'Garmin 授权缺失',
    });
    renderPage();

    fireEvent.click(await screen.findByRole('button', { name: '同步' }));

    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('同步未完成'));
    expect(screen.getByText(/AUTH_REQUIRED.*Garmin 授权缺失/).closest('details')).not.toHaveAttribute('open');
    expect(screen.queryByText(/任务 #12 完成/)).not.toBeInTheDocument();
  });

  it('已连接的 COROS 使用同一逐项确认入口', async () => {
    listSourcesMock.mockResolvedValue({
      items: [{ ...source, id: 2, source_type: 'coros_mcp', name: 'COROS 主源' }],
      total: 1,
    });
    renderPage();

    const button = await screen.findByRole('button', { name: '同步' });
    expect(button).toBeEnabled();
    fireEvent.click(button);
    expect(triggerSyncMock).toHaveBeenCalledWith(2, expect.objectContaining({ approvalFlowId: expect.any(String) }));
  });
});


it('registers and tests an existing MCP without starting the managed sidecar', async () => {
  listSourcesMock.mockResolvedValue({ items: [], total: 0 });
  const api = vi.mocked(request);
  api.mockImplementation(async (path) => {
    if (path === '/desktop/garmin-sidecar') return { state: 'not_bundled', bundled: false };
    if (path === '/sources/capability-grants') {
      return { version: 1, providers: {}, totals: { tools: 0, granted: 0, pending: 0, changed: 0 } };
    }
    if (path === '/sources') return source;
    if (path === '/sources/1/test') {
      listSourcesMock.mockResolvedValue({ items: [source], total: 1 });
      return { ok: true };
    }
    throw new Error(path);
  });
  renderPage();
  fireEvent.click(await screen.findByRole('button', { name: '连接现有 MCP' }));

  expect(await screen.findByRole('button', { name: '测试现有 MCP 连接' })).toBeEnabled();
  expect(api.mock.calls.map(([path]) => path).filter((path) => path !== '/sources/capability-grants'))
    .toEqual(['/desktop/garmin-sidecar', '/sources', '/sources/1/test']);
  expect(await screen.findByRole('button', { name: '同步' })).toBeEnabled();
});

it('shows the activity enrichment failure from an incomplete sync', async () => {
  triggerSyncMock.mockResolvedValue({
    ...succeededJob, status: 'partial', error_code: 'ACTIVITY_ENRICHMENT_PARTIAL',
    events: [{ level: 'warning', code: 'GET_ACTIVITY_SPLITS_HTTP_503' }],
  });
  renderPage();
  fireEvent.click(await screen.findByRole('button', { name: '同步' }));

  expect(await screen.findByText(/GET_ACTIVITY_SPLITS_HTTP_503/)).toBeInTheDocument();
});


it('uses the same sync route with a health scope and shows provider issues', async () => {
  triggerSyncMock.mockResolvedValue({
    ...succeededJob, scope: 'health', status: 'partial',
    health: {
      created: 2, updated: 0, duplicate: 1, rejected: 0,
      start_date: '2026-11-25', end_date: '2026-11-25',
      issues: { get_hrv_data: 'HEALTH_SHAPE_INVALID' },
    },
  });
  renderPage();
  fireEvent.click(await screen.findByRole('button', { name: '健康同步' }));
  await waitFor(() => expect(triggerSyncMock).toHaveBeenCalledWith(1, expect.objectContaining({ scope: 'health' })));
  expect(await screen.findByText(/get_hrv_data HEALTH_SHAPE_INVALID/)).toBeInTheDocument();
});

it('显示本次参数，点击后才把当前绑定提交给负责人确认接口', async () => {
  let finish!: (job: SyncJob) => void;
  triggerSyncMock.mockReturnValueOnce(new Promise<SyncJob>((resolve) => { finish = resolve; }));
  const challenge = {
    id: '2f86e37abcf64884b60d8f336757fe2f', provider: 'garmin', tool: 'get_hrv_data',
    category: 'sleep_hrv', schema_hash: 'b'.repeat(64), arguments_hash: 'e'.repeat(64),
    arguments: { date: '2026-11-25', return_timeseries: true },
    schema: { type: 'object' }, purpose: 'health',
  } as const;
  vi.mocked(getSyncApproval).mockResolvedValue({
    state: 'APPROVAL_REQUIRED', challenge, request_in_flight: false, dispatched_reads: 0,
  });
  vi.mocked(decideSyncApproval).mockResolvedValue({
    state: 'APPROVED', challenge: null, request_in_flight: false, dispatched_reads: 0,
  });
  renderPage();
  fireEvent.click(await screen.findByRole('button', { name: '健康同步' }));
  const approve = await screen.findByRole('button', { name: '批准本次读取' });
  expect(screen.getByText('return_timeseries')).toBeVisible();
  expect(screen.getByText('"2026-11-25"')).toBeVisible();
  expect(decideSyncApproval).not.toHaveBeenCalled();
  fireEvent.click(approve);
  await waitFor(() => expect(decideSyncApproval).toHaveBeenCalledWith(1, expect.any(String), challenge, 'approve'));
  await act(async () => finish(succeededJob));
});

it('等待后端完成已派发的读取后才展示最终取消', async () => {
  let finish!: (job: SyncJob) => void;
  triggerSyncMock.mockReturnValueOnce(new Promise<SyncJob>((resolve) => { finish = resolve; }));
  vi.mocked(getSyncApproval).mockResolvedValue({
    state: 'SYNCING', challenge: null, request_in_flight: true, dispatched_reads: 1,
  });
  vi.mocked(cancelSyncApproval).mockResolvedValue(undefined);
  renderPage();
  fireEvent.click(await screen.findByRole('button', { name: '健康同步' }));
  fireEvent.click(await screen.findByRole('button', { name: '取消同步' }));

  expect(await screen.findByText('正在取消')).toBeVisible();
  expect(screen.getByText(/读取已经交给连接服务/)).toBeVisible();
  expect(screen.queryByText('已取消', { exact: true })).not.toBeInTheDocument();
  expect(cancelSyncApproval).toHaveBeenCalledWith(1, expect.any(String));

  vi.mocked(getSyncApproval).mockResolvedValue({
    state: 'CANCELLED', challenge: null, request_in_flight: false, dispatched_reads: 1,
  });
  expect(await screen.findByText('已取消', { exact: true })).toBeVisible();
  await act(async () => finish({ ...succeededJob, status: 'cancelled',
    error_code: 'OWNER_APPROVAL_CANCELLED', mcp_dispatched_reads: 1 }));
  expect(screen.getByText(/已派发 1 项读取/)).toBeVisible();
});


it('starts COROS preparation without a preconfigured client ID', async () => {
  vi.mocked(startCorosOAuth).mockRejectedValue(new ApiError({
    code: 'COROS_CLIENT_REGISTRATION_NETWORK',
    message: '无法完成 COROS 客户端注册，请检查网络后重试',
    http_status: 502,
  }));
  renderPage();
  const button = await screen.findByRole('button', { name: '连接 COROS' });
  expect(button).toBeEnabled();
  fireEvent.click(button);
  await waitFor(() => expect(startCorosOAuth).toHaveBeenCalledWith(undefined));
  expect(await screen.findByRole('alert')).toHaveTextContent('请检查网络后重试');
});

it('retries a COROS connection check without starting OAuth again', async () => {
  const authorized = {
    source_id: 2,
    authorized: true,
    state: 'authorized',
    expires_at: null,
    has_refresh_token: true,
    scope: 'mcp.tools',
    client_id_configured: true,
  };
  corosStatusMock.mockResolvedValueOnce({ ...authorized, source_status: 'connection_test_failed' })
    .mockResolvedValue({ ...authorized, source_status: 'connected' });
  vi.mocked(testCorosConnection).mockResolvedValue({ ok: true, message: 'COROS 连接测试通过' });
  renderPage();
  fireEvent.click(await screen.findByRole('button', { name: '重试连接测试' }));
  await waitFor(() => expect(testCorosConnection).toHaveBeenCalledWith(2));
  await waitFor(() => expect(screen.queryByRole('button', { name: '重试连接测试' })).not.toBeInTheDocument());
  expect(startCorosOAuth).not.toHaveBeenCalled();
});


it('keeps COROS unready during startup recovery and refreshes the page after handshake', async () => {
  const authorized = {
    source_id: 2,
    authorized: true,
    state: 'authorized',
    expires_at: null,
    has_refresh_token: true,
    scope: 'mcp.tools',
    client_id_configured: true,
  };
  corosStatusMock.mockResolvedValueOnce({ ...authorized, source_status: 'connecting' })
    .mockResolvedValue({ ...authorized, source_status: 'connected' });
  renderPage();
  const button = await screen.findByRole('button', { name: '重新授权' });
  expect(button).toBeDisabled();
  expect(screen.getAllByText(/正在测试连接/).length).toBeGreaterThan(0);
  await waitFor(() => expect(button).toBeEnabled(), { timeout: 3000 });
  expect(corosStatusMock).toHaveBeenCalledTimes(2);
  expect(listSourcesMock).toHaveBeenCalledTimes(2);
  expect(startCorosOAuth).not.toHaveBeenCalled();
  expect(testCorosConnection).not.toHaveBeenCalled();
});
