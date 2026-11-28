import { request } from './client';

export interface RouteKey {
  scope: 'system' | 'agent' | 'task';
  agent_key: string;
  task_key: string;
}

export interface RouteAssignment extends RouteKey {
  profile_id: number;
}

export interface RoutingTask {
  key: string;
  name: string;
  required_capabilities: string[];
}

export interface EffectiveModel {
  profile_id: number | null;
  name: string | null;
  provider_key: string | null;
  model: string | null;
  scope: string | null;
  error_code: string | null;
  message: string | null;
  price_status: string | null;
  price_message: string | null;
  capabilities: Record<string, boolean | number | null>;
}

export const getRoutingCatalog = () =>
  request<{ agents: { key: string; name: string; tasks: RoutingTask[] }[] }>('/settings/model-routing/catalog');
export const getModelRoutes = () => request<RouteAssignment[]>('/settings/model-routes');
export const putModelRoute = (payload: RouteAssignment) =>
  request<void>('/settings/model-routes', { method: 'PUT', body: payload });
export const clearModelRoute = ({ scope, agent_key, task_key }: RouteKey) =>
  request<void>(`/settings/model-routes?${new URLSearchParams({ scope, agent_key, task_key })}`, { method: 'DELETE' });
export const getEffectiveModel = (agent_key: string, task_key: string) =>
  request<EffectiveModel>(`/settings/model-routing/effective?${new URLSearchParams({ agent_key, task_key })}`);
