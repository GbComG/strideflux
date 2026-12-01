/** Agent 权限模式 API（`/agent/permission`）。
 *
 * 权限本身由 DSH 原生 permission-presets / fs-sandbox 执行，前端只负责展示与切换。
 * 本运行时没有权限 RPC，切换在**下一个任务**生效，界面必须如实说明。
 */
import { request } from './client';

export type AgentPermissionMode = 'read_only' | 'workspace_write' | 'full_access';

export interface PermissionModeOption {
  mode: AgentPermissionMode;
  preset: string;
  sandbox: string;
  approval: string;
  label: string;
  description: string;
}

export interface AgentPermission {
  mode: AgentPermissionMode;
  preset: string;
  sandbox: string;
  approval: string;
  label: string;
  description: string;
  modes: PermissionModeOption[];
  workspace: string;
  workspace_is_default: boolean;
  pending_approvals: Array<Record<string, unknown>>;
  restart_required: boolean;
  approval_channel: boolean;
  full_access_enabled: boolean;
}

export function getAgentPermission(signal?: AbortSignal): Promise<AgentPermission> {
  return request<AgentPermission>('/agent/permission', { signal });
}

export function setAgentPermission(
  mode: AgentPermissionMode,
  workspace?: string,
): Promise<AgentPermission> {
  const body: Record<string, unknown> = { mode };
  // 不传时保持后端已保存的授权目录；传空字符串表示回到默认工作区。
  if (workspace !== undefined) body.workspace = workspace;
  return request<AgentPermission>('/agent/permission', { method: 'PUT', body });
}

/** POST /agent/artifacts/open —— 在资源管理器中定位产物文件（仅授权工作区内）。 */
export function openAgentArtifact(path: string): Promise<{ opened: string; directory: string }> {
  return request<{ opened: string; directory: string }>('/agent/artifacts/open', {
    method: 'POST',
    body: { path },
  });
}

/** POST /agent/runs/{runId}/approvals/{requestId} —— 应答一次审批（只覆盖本次操作）。 */
export function decideAgentApproval(
  runId: string,
  requestId: string,
  decision: 'allow' | 'deny',
): Promise<{ request_id: string; decision: string; run_id: string }> {
  return request(`/agent/runs/${encodeURIComponent(runId)}/approvals/${encodeURIComponent(requestId)}`, {
    method: 'POST',
    body: { decision },
  });
}

/** POST /agent/workspace/pick —— 打开 Windows 原生目录选择框（桌面本地调用）。 */
export function pickAgentWorkspace(): Promise<{ path: string }> {
  return request<{ path: string }>('/agent/workspace/pick', { method: 'POST' });
}
