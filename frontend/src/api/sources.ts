/**
 * sources 域：数据源列表、同步任务与用户主动触发的手动同步。
 * 列表/任务只读；同步只由按钮点击触发，不在页面加载时自动发送。
 */
import { request } from './client';
import type { DataSource } from './types';

export interface SourceList {
  items: DataSource[];
  total: number;
}

export interface TrainingMetricsSummary {
  executed: boolean;
  status: 'succeeded' | 'partial' | 'failed' | 'skipped' | string;
  reason: string | null;
  start_date: string | null;
  end_date: string | null;
  window_days: number | null;
  fetched_days: number | null;
  days_with_data: number | null;
  created: number | null;
  updated: number | null;
  duplicate: number | null;
  rejected: number | null;
  failed: number | null;
  error_code: string | null;
  error_message: string | null;
  last_synced_at: string | null;
}

export interface SyncJob {
  id: number;
  data_source_id: number;
  trigger_type: string;
  status: string;
  approval_required?: boolean;
  mcp_dispatched_reads?: number | null;
  fetched: number;
  created: number;
  updated: number;
  merged: number;
  skipped_duplicate: number;
  skipped_invalid: number;
  failed_records: number;
  pages?: number | null;
  duration_ms?: number | null;
  started_at: string | null;
  finished_at: string | null;
  error_code: string | null;
  error_message: string | null;
  /** T10 训练指标子任务结果；不影响活动同步已提交的数据。 */
  training_metrics?: TrainingMetricsSummary | null;
  scope?: 'activities' | 'health';
  health?: {
    created: number; updated: number; duplicate: number; rejected: number;
    start_date: string; end_date: string; issues: Record<string, string>;
  } | null;
  events?: Pick<SyncLogEvent, 'level' | 'code'>[];
}

export interface SyncJobList {
  items: SyncJob[];
  total: number;
}

export interface SyncLogEvent {
  id: number;
  sync_job_id: number;
  level: string;
  event_type: string;
  code: string | null;
  message: string | null;
  approval?: Record<string, string | number | null> | null;
  created_at: string | null;
}

export interface SyncLogList {
  items: SyncLogEvent[];
  total: number;
}

export interface CorosOAuthStatus {
  source_id: number | null;
  authorized: boolean;
  state: 'not_connected' | 'authorized' | 'reauthorization_required' | string;
  expires_at: string | null;
  has_refresh_token: boolean;
  scope: string | null;
  client_id_configured: boolean;
  source_name?: string | null;
  source_status?: string | null;
}

export interface CorosOAuthStart {
  authorization_url: string;
  source_id: number;
  redirect_uri: string;
  expires_in: number;
  pkce: 'S256' | string;
  source_name?: string;
}

export function listSources(options: { signal?: AbortSignal } = {}): Promise<SourceList> {
  return request<SourceList>('/sources', { signal: options.signal });
}

export function getCorosOAuthStatus(
  options: { signal?: AbortSignal; sourceId?: number | string } = {},
): Promise<CorosOAuthStatus> {
  const query = options.sourceId === undefined ? '' : `?source_id=${encodeURIComponent(String(options.sourceId))}`;
  return request<CorosOAuthStatus>(`/sources/coros/oauth/status${query}`, { signal: options.signal });
}

export function startCorosOAuth(sourceId?: number | string): Promise<CorosOAuthStart> {
  return request<CorosOAuthStart>('/sources/coros/oauth/start', {
    method: 'POST',
    timeoutMs: 45_000,
    body: sourceId === undefined ? {} : { source_id: Number(sourceId) },
  });
}

export function testCorosConnection(sourceId: number): Promise<{ ok: boolean; message: string }> {
  return request<{ ok: boolean; message: string }>(`/sources/${sourceId}/test`, {
    method: 'POST',
    timeoutMs: 45_000,
  });
}

export function logoutCoros(sourceId?: number | string): Promise<{
  source_id: number;
  logged_out: boolean;
  remote_revoked: boolean;
}> {
  return request<{ source_id: number; logged_out: boolean; remote_revoked: boolean }>(
    '/sources/coros/logout',
    {
      method: 'POST',
      body: sourceId === undefined ? {} : { source_id: Number(sourceId) },
    },
  );
}

export function listSyncJobs(
  sourceId: number | string,
  limit = 20,
  options: { signal?: AbortSignal } = {},
): Promise<SyncJobList> {
  return request<SyncJobList>(
    `/sources/${encodeURIComponent(String(sourceId))}/sync-jobs?limit=${limit}`,
    { signal: options.signal },
  );
}

/** GET /sources/{id}/logs?job_id= —— 任务事件日志（只读，不触发同步）。 */
export function listSyncLogs(
  sourceId: number | string,
  jobId: number | string,
  options: { signal?: AbortSignal } = {},
): Promise<SyncLogList> {
  return request<SyncLogList>(
    `/sources/${encodeURIComponent(String(sourceId))}/logs?job_id=${encodeURIComponent(String(jobId))}`,
    { signal: options.signal },
  );
}

/** 手动同步是同步执行的长请求：后端完成后才返回最终 job，不能用 10s 默认超时。 */
export const SYNC_REQUEST_TIMEOUT_MS = 120_000;

export interface SyncApproval {
  id: string;
  provider: 'garmin' | 'coros';
  tool: string;
  category: string;
  schema_hash: string;
  arguments_hash: string;
  arguments: Record<string, unknown>;
  schema: Record<string, unknown>;
  purpose: 'activities' | 'health';
}

export interface SyncApprovalState {
  state: 'CONNECTED' | 'APPROVAL_REQUIRED' | 'APPROVED' | 'SYNCING' | 'SYNCED' | 'FAILED' | 'CANCELLING' | 'CANCELLED';
  challenge: SyncApproval | null;
  request_in_flight: boolean;
  dispatched_reads: number;
}

function approvalPath(sourceId: number, flowId: string) {
  return '/sources/' + sourceId + '/sync-approvals/' + encodeURIComponent(flowId);
}

export function getSyncApproval(sourceId: number, flowId: string, signal: AbortSignal) {
  return request<SyncApprovalState>(approvalPath(sourceId, flowId), { signal });
}

export function decideSyncApproval(sourceId: number, flowId: string, approval: SyncApproval, decision: 'approve' | 'reject') {
  const { id, provider, tool, schema_hash, arguments_hash } = approval;
  return request<SyncApprovalState>(approvalPath(sourceId, flowId), {
    method: 'POST', body: { challenge_id: id, decision, provider, tool, schema_hash, arguments_hash },
  });
}

export function cancelSyncApproval(sourceId: number, flowId: string) {
  return request<void>(approvalPath(sourceId, flowId), { method: 'DELETE' });
}

/**
 * POST /sources/{id}/sync —— 用户主动点击后才调用。
 * HTTP 202 只说明请求被接受；必须读取返回 job 的最终 status，不能默认成功。
 */
export function triggerSync(
  sourceId: number | string,
  options: { signal?: AbortSignal; timeoutMs?: number; scope?: 'health'; approvalFlowId?: string } = {},
): Promise<SyncJob> {
  return request<SyncJob>(
    `/sources/${encodeURIComponent(String(sourceId))}/sync`,
    {
      method: 'POST',
      body: { scope: options.scope, approval_flow_id: options.approvalFlowId },
      signal: options.signal,
      timeoutMs: options.timeoutMs ?? SYNC_REQUEST_TIMEOUT_MS,
    },
  );
}

