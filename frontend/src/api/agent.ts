/** Agent 工具、单轮问答和持久会话 API。 */
import type { PlanPreview } from '../features/agent/PlanProposalCard';
import { API_BASE_URL, ApiError, request, toApiError } from './client';
import { translate } from '../i18n';

/** 工具参数 JSON Schema 片段（只读展示用，前端不做参数校验） */
export interface AgentToolParameters {
  type: string;
  description?: string;
  enum?: string[];
  default?: unknown;
  minimum?: number;
  maximum?: number;
  required?: string[];
  properties?: Record<string, unknown>;
  additionalProperties?: boolean;
}

export interface AgentTool {
  name: string;
  description: string;
  parameters: AgentToolParameters;
  permission_scope: string;
  timeout_s: number;
  max_items: number;
}

export interface AgentToolList {
  items: AgentTool[];
  total: number;
  /** 后端阶段说明文本；前端不据此推断能力 */
  phase?: string;
}

/** GET /api/v1/agent/tools —— ToolRegistry 只读视图 */
export function listAgentTools(options: { signal?: AbortSignal } = {}): Promise<AgentToolList> {
  return request<AgentToolList>('/agent/tools', { signal: options.signal });
}

/** 单次工具调用摘要：只含可展示的元信息，不含模型原始推理或 SQL */
export interface AgentToolCallTrace {
  name: string;
  arguments: Record<string, unknown>;
  ok: boolean;
  status: string;
  duration_ms: number;
  error_code: string | null;
  error_message: string | null;
}

/** 后端逐项数值核验结果；数值正文只能来自这里标记为 verified 的 figure */
export interface AgentVerificationItem {
  figure_id: string;
  label: string;
  status: 'verified' | 'unverified';
  reason: string | null;
  display: string | null;
}

export interface AgentVerification {
  status: 'verified' | 'partial' | 'failed' | 'not_applicable';
  figures_total: number;
  figures_verified: number;
  figures_unverified: number;
  items: AgentVerificationItem[];
  message: string | null;
}

export interface AgentChatResponse {
  answer: string;
  tool_calls: AgentToolCallTrace[];
  model: string;
  rounds: number;
  truncated_tool_calls: number;
  tool_call_limit: number;
  data_source: string;
  /** 单轮入口不保存会话。 */
  persisted: boolean;
  generated_at: string;
  verification?: AgentVerification;
}

/** POST /api/v1/agent/chat —— 无状态单轮问答，模型调用较慢故放宽超时 */
export function sendAgentMessage(
  message: string,
  options: { signal?: AbortSignal } = {},
): Promise<AgentChatResponse> {
  return request<AgentChatResponse>('/agent/chat', {
    method: 'POST',
    body: { message },
    timeoutMs: 120_000,
    signal: options.signal,
  });
}

export interface AgentConversation {
  id: number;
  title: string | null;
  created_at: string;
  updated_at: string;
  busy: boolean;
}

export interface AgentConversationPage {
  items: AgentConversation[];
  next_cursor: string | null;
}

export type AgentMessageState = 'legacy' | 'pending' | 'running' | 'completed' | 'failed' | 'unknown';

export interface AgentConversationMessage {
  id: number;
  conversation_id: number;
  request_key: string | null;
  role: 'user' | 'assistant';
  state: AgentMessageState;
  content: string | null;
  created_at: string;
  verification_status: AgentVerification['status'] | null;
  error_code: string | null;
  error_message: string | null;
  plan_preview?: PlanPreview | null;
}

export interface AgentMessagePage {
  items: AgentConversationMessage[];
  next_before_id: number | null;
}

export interface AgentTurnRequest {
  content: string;
  request_key: string;
}

export interface AgentConversationTurn {
  user_message_id: number;
  assistant: AgentConversationMessage;
}

export interface AgentToolAudit {
  id: number;
  assistant_message_id: number;
  tool_name: string;
  state: 'pending' | 'running' | 'ok' | 'error' | 'unknown' | 'denied' | 'rejected' | 'cancelled';
  error_code: string | null;
  duration_ms: number | null;
  created_at: string;
  started_at: string | null;
  summary: { items_shown: number; truncated: boolean } | null;
}

export interface AgentToolAuditPage {
  items: AgentToolAudit[];
  next_before_id: number | null;
}

export function createAgentConversation(signal?: AbortSignal): Promise<AgentConversation> {
  return request<AgentConversation>('/agent/conversations', { method: 'POST', signal });
}

export function listAgentConversations(
  options: { cursor?: string; q?: string; signal?: AbortSignal } = {},
): Promise<AgentConversationPage> {
  const query = new URLSearchParams();
  if (options.cursor) query.set('cursor', options.cursor);
  if (options.q) query.set('q', options.q);
  const suffix = query.size ? `?${query}` : '';
  return request<AgentConversationPage>(`/agent/conversations${suffix}`, { signal: options.signal });
}

export function renameAgentConversation(id: number, title: string): Promise<AgentConversation> {
  return request<AgentConversation>(`/agent/conversations/${id}`, { method: 'PATCH', body: { title } });
}

export function deleteAgentConversation(id: number): Promise<void> {
  return request<void>(`/agent/conversations/${id}`, { method: 'DELETE' });
}

export interface AgentBudget {
  day_used: string;
  day_limit: string;
  day_reserved: string;
  month_used: string;
  month_limit: string;
  month_reserved: string;
  currency: string;
  recent_requests: number;
}

export function getAgentBudget(options: { signal?: AbortSignal } = {}): Promise<AgentBudget> {
  return request<AgentBudget>('/agent/budget', { signal: options.signal });
}

export function listAgentMessages(
  id: number,
  options: { beforeId?: number; requestKey?: string; signal?: AbortSignal } = {},
): Promise<AgentMessagePage> {
  const query = new URLSearchParams();
  if (options.beforeId !== undefined) query.set('before_id', String(options.beforeId));
  if (options.requestKey) query.set('request_key', options.requestKey);
  return request<AgentMessagePage>(`/agent/conversations/${id}/messages${query.size ? `?${query}` : ''}`, {
    signal: options.signal,
  });
}

/** Both 200 and 202 return the same body. Read assistant.state to handle replay and completion. */
export function sendAgentTurn(id: number, turn: AgentTurnRequest, signal?: AbortSignal): Promise<AgentConversationTurn> {
  return request<AgentConversationTurn>(`/agent/conversations/${id}/messages`, {
    method: 'POST', body: turn, timeoutMs: 120_000, signal,
  });
}

export function listAgentToolAudits(
  conversationId: number,
  assistantId: number,
  options: { beforeId?: number; signal?: AbortSignal } = {},
): Promise<AgentToolAuditPage> {
  const query = new URLSearchParams({ conversation_id: String(conversationId) });
  if (options.beforeId !== undefined) query.set('before_id', String(options.beforeId));
  return request<AgentToolAuditPage>(`/agent/messages/${assistantId}/tool-calls?${query}`, {
    signal: options.signal,
  });
}


export type AgentLiveTool = Pick<AgentToolAudit, 'id' | 'tool_name' | 'state'>;

export interface AgentTurnSnapshot {
  user: AgentConversationMessage | null;
  assistant: AgentConversationMessage;
  tools: AgentLiveTool[];
}

/** Observe one admitted turn. This request never submits or retries a prompt. */
export async function watchAgentTurn(
  id: number, key: string, onSnapshot: (snapshot: AgentTurnSnapshot) => void, signal: AbortSignal,
): Promise<void> {
  const query = new URLSearchParams({ request_key: key });
  const response = await fetch(API_BASE_URL + '/agent/conversations/' + id + '/turn-events?' + query, {
    headers: { Accept: 'text/event-stream' }, signal,
  });
  if (!response.ok) throw await toApiError(response);
  if (!response.headers.get('content-type')?.startsWith('text/event-stream') || !response.body) {
    throw new ApiError({ code: 'AGENT_SSE_UNAVAILABLE', message: translate('apiAgent.realtimeUnavailable') });
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let pending = '';
  try {
    while (!signal.aborted) {
      const { done, value } = await reader.read();
      if (done) break;
      pending += decoder.decode(value, { stream: true });
      let boundary = /\r?\n\r?\n/.exec(pending);
      while (boundary) {
        const frame = pending.slice(0, boundary.index).split(/\r?\n/);
        pending = pending.slice(boundary.index + boundary[0].length);
        const event = frame.find((line) => line.startsWith('event:'))?.slice(6).trim();
        if (event === 'done' || event === 'reconnect') return;
        if (event === 'snapshot') {
          const data = frame.filter((line) => line.startsWith('data:')).map((line) => line.slice(5)).join('\n');
          const value = JSON.parse(data) as AgentTurnSnapshot;
          if (value.assistant?.conversation_id === id && value.assistant.request_key === key
            && Array.isArray(value.tools)) onSnapshot(value);
        }
        boundary = /\r?\n\r?\n/.exec(pending);
      }
      if (pending.length > 2_000_000) throw new Error('Invalid Agent SSE event size');
    }
  } finally {
    await reader.cancel().catch(() => undefined);
    reader.releaseLock();
  }
}
