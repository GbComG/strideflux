/** DSH 驱动的 Agent 任务 API（`/agent/runs`）。
 *
 * 与旧的 `/agent/chat` / `/agent/conversations/*` 并存：旧接口保留为降级路径。
 * 这里的状态全部来自后端转发的运行时真实事件，前端不做任何进度猜测。
 */
import { translate } from '../i18n';
import { API_BASE_URL, ApiError, request, toApiError } from './client';

/** 后端归一化后的执行事件（类型见 `AgentRunEventType`，其余字段随事件变化）。 */
export type AgentRunEventType =
  | 'run_started'
  | 'plan_updated'
  | 'tool_call_started'
  | 'tool_call_completed'
  | 'tool_call_failed'
  | 'approval_required'
  | 'approval_settled'
  | 'approval_denied_automatic'
  | 'answer'
  | 'run_completed'
  | 'run_failed'
  | 'run_idle';

export interface AgentRunEvent {
  type: AgentRunEventType | string;
  tool?: string;
  call_id?: string;
  arguments?: string;
  step?: number;
  turn?: number;
  ok?: boolean;
  summary?: string;
  text?: string;
  finish_reason?: string | null;
  error?: string | null;
  code?: string;
  message?: string;
  reason?: string;
  request_id?: string;
  targets?: string[];
}

export type AgentRunStatus = 'running' | 'completed' | 'failed' | 'cancelled';

export interface AgentRun {
  run_id: string;
  session_id: string;
  status: AgentRunStatus;
  finish_reason: string | null;
  final_text: string;
  error: string | null;
  events: AgentRunEvent[];
}

/** POST /api/v1/agent/runs —— 提交任务，返回 run 句柄 */
export function startAgentRun(
  prompt: string,
  options: { sessionId?: string | null; conversationId?: number | null; timeZone?: string; signal?: AbortSignal } = {},
): Promise<AgentRun> {
  return request<AgentRun>('/agent/runs', {
    method: 'POST',
    body: {
      prompt,
      session_id: options.sessionId ?? null,
      conversation_id: options.conversationId ?? null,
      time_zone: options.timeZone ?? 'Asia/Shanghai',
    },
    signal: options.signal,
    timeoutMs: 60_000,
  });
}

/** GET /api/v1/agent/runs —— 最近任务（含重启前的历史记录） */
export async function listAgentRuns(
  limit = 20, options: { signal?: AbortSignal; conversationId?: number } = {},
): Promise<AgentRun[]> {
  const query = new URLSearchParams({ limit: String(limit) });
  if (options.conversationId !== undefined) query.set('conversation_id', String(options.conversationId));
  const payload = await request<{ items: AgentRun[] }>(`/agent/runs?${query}`, { signal: options.signal });
  return Array.isArray(payload.items) ? payload.items : [];
}

/** GET /api/v1/agent/runs/{id} —— 快照（刷新页面后恢复用） */
export function getAgentRun(runId: string, options: { signal?: AbortSignal } = {}): Promise<AgentRun> {
  return request<AgentRun>(`/agent/runs/${encodeURIComponent(runId)}`, { signal: options.signal });
}

/** GET /api/v1/agent/runs/{id}/events —— SSE 订阅；返回取消函数 */
export async function watchAgentRun(
  runId: string, onEvent: (event: AgentRunEvent) => void, signal: AbortSignal,
): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/agent/runs/${encodeURIComponent(runId)}/events`, {
    headers: { Accept: 'text/event-stream' },
    signal,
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
        const eventName = frame.find((line) => line.startsWith('event:'))?.slice(6).trim();
        const data = frame.filter((line) => line.startsWith('data:')).map((line) => line.slice(5)).join('\n');
        if (eventName === 'run' && data) {
          try {
            const parsed = JSON.parse(data) as AgentRunEvent;
            if (parsed && typeof parsed.type === 'string') onEvent(parsed);
          } catch {
            // 单帧损坏不应中断整条执行流；下一帧继续。
          }
        }
        boundary = /\r?\n\r?\n/.exec(pending);
      }
    }
  } finally {
    await reader.cancel().catch(() => undefined);
    reader.releaseLock();
  }
}
