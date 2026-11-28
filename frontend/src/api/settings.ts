import { request } from './client';
import type {
  LlmConnectionTestResult,
  LlmProviderPresetList,
  SettingsResponse,
} from './types';

/** GET /api/v1/settings —— 偏好字典 + LLM 配置状态（不含明文密钥） */
export function getSettings(options: { signal?: AbortSignal } = {}): Promise<SettingsResponse> {
  return request<SettingsResponse>('/settings', { signal: options.signal });
}

interface ModelSettingsUpdate {
  base_url: string;
  model: string;
  api_key?: string;
}

export function updateModelSettings(payload: ModelSettingsUpdate): Promise<SettingsResponse> {
  return request<SettingsResponse>('/settings/llm', { method: 'PUT', body: payload });
}

/** DELETE /settings/llm —— 清空已保存的模型配置（不影响本机根密钥） */
export function deleteModelSettings(): Promise<SettingsResponse> {
  return request<SettingsResponse>('/settings/llm', { method: 'DELETE' });
}

/** GET /settings/llm/presets —— 供应商地址模板 */
export function getLlmPresets(): Promise<LlmProviderPresetList> {
  return request<LlmProviderPresetList>('/settings/llm/presets');
}

/** PUT /settings —— 只更新界面偏好（调用方负责合并原有偏好，避免覆盖） */
export function updatePreferences(
  preferences: Record<string, unknown>,
): Promise<SettingsResponse> {
  return request<SettingsResponse>('/settings', { method: 'PUT', body: { preferences } });
}

/** POST /settings/llm/test —— 经预算与审计的最小连接测试（失败结果也是 200） */
export function testModelConnection(
  options: { timeoutMs?: number } = {},
): Promise<LlmConnectionTestResult> {
  return request<LlmConnectionTestResult>('/settings/llm/test', {
    method: 'POST',
    // 连接测试要等上游超时（后端默认 45s），前端不能比后端先放弃。
    timeoutMs: options.timeoutMs ?? 60_000,
  });
}
