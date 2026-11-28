import { request } from './client';
import type { LlmConnectionTestResult } from './types';

export interface ModelProfile {
  id: number;
  name: string;
  provider_key: string;
  base_url: string | null;
  model: string | null;
  api_key_configured: boolean;
  api_key_masked: string | null;
  temperature: number | null;
  max_tokens: number | null;
  enabled: boolean;
  connection_status: string | null;
  tested_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface ModelLibrary {
  profiles: ModelProfile[];
  default_profile_id: number | null;
}

export interface ModelProfileInput {
  name: string;
  provider_key: string;
  base_url: string;
  model: string;
  api_key?: string;
  enabled?: boolean;
}

const path = '/settings/model-profiles';

export const getModelProfiles = () => request<ModelLibrary>(path);
export const saveModelProfile = (payload: ModelProfileInput, id?: number) =>
  request<ModelProfile>(id === undefined ? path : `${path}/${id}`, {
    method: id === undefined ? 'POST' : 'PATCH',
    body: payload,
  });
export const setModelProfileEnabled = (id: number, enabled: boolean) =>
  request<ModelProfile>(`${path}/${id}`, { method: 'PATCH', body: { enabled } });
export const deleteModelProfile = (id: number) =>
  request<void>(`${path}/${id}`, { method: 'DELETE' });
export const selectDefaultProfile = (profileId: number) =>
  request<void>(`${path}/default`, { method: 'PUT', body: { profile_id: profileId } });
export const testModelProfile = (id: number) =>
  request<LlmConnectionTestResult>(`${path}/${id}/test`, { method: 'POST', timeoutMs: 60_000 });
