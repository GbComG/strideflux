/** 日常只读能力包 API（一键授权 / 查看 / 撤销）。 */
import { request } from './client';

export type GrantStatus = 'granted' | 'pending_schema' | 'schema_changed' | 'not_granted';

export interface GrantTool {
  tool: string;
  category: string;
  status: GrantStatus;
  schema_hash: string | null;
  observed_schema_hash: string | null;
  granted_at: string | null;
}

export interface GrantProvider {
  granted: boolean;
  granted_at: string | null;
  tools: GrantTool[];
  granted_count: number;
  pending_count: number;
  changed_count: number;
}

export interface GrantReport {
  version: number;
  providers: Record<string, GrantProvider>;
  totals: { tools: number; granted: number; pending: number; changed: number };
}

/** GET /api/v1/sources/capability-grants */
export function getCapabilityGrants(options: { signal?: AbortSignal } = {}): Promise<GrantReport> {
  return request<GrantReport>('/sources/capability-grants', { signal: options.signal });
}

/** POST /api/v1/sources/capability-grants —— 一键授权日常只读能力 */
export function grantCapabilityBundle(
  providers?: string[], options: { signal?: AbortSignal } = {},
): Promise<GrantReport> {
  return request<GrantReport>('/sources/capability-grants', {
    method: 'POST',
    body: providers ? { providers } : {},
    signal: options.signal,
  });
}

/** DELETE /api/v1/sources/capability-grants —— 撤销单个 Provider 或全部 */
export function revokeCapabilityBundle(
  provider?: string, options: { signal?: AbortSignal } = {},
): Promise<GrantReport> {
  const query = provider ? `?provider=${encodeURIComponent(provider)}` : '';
  return request<GrantReport>(`/sources/capability-grants${query}`, {
    method: 'DELETE', signal: options.signal,
  });
}
