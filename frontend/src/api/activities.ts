/**
 * activities 域接口：列表与详情。
 * 契约：docs/contracts/openapi.yaml -> /activities, /activities/{id}
 * 前端只透传后端字段，不做配速/里程/区间占比等任何计算。
 */
import { request } from './client';
import type {
  Activity,
  ActivityDetail,
  ActivityLaps,
  ActivityPage,
  ActivityStream,
  ListActivitiesParams,
} from './types';

/** GET /api/v1/activities —— 分页 + 多维筛选 */
export function listActivities(
  params: ListActivitiesParams = {},
  options: { signal?: AbortSignal } = {},
): Promise<ActivityPage> {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === '') continue;
    query.set(key, String(value));
  }
  const search = query.toString();
  return request<ActivityPage>(`/activities${search ? `?${search}` : ''}`, {
    signal: options.signal,
  });
}

/** GET /api/v1/activities/{id} —— 单次训练详情 */
export function getActivity(
  id: number | string,
  options: { signal?: AbortSignal } = {},
): Promise<ActivityDetail> {
  return request<ActivityDetail>(`/activities/${encodeURIComponent(String(id))}`, {
    signal: options.signal,
  });
}

/** GET /api/v1/activities/{id}/laps —— 分段 + COROS 圈组（full / 1000m / 400m），后端原样返回 */
export function getActivityLaps(
  id: number | string,
  options: { signal?: AbortSignal } = {},
): Promise<ActivityLaps> {
  return request<ActivityLaps>(`/activities/${encodeURIComponent(String(id))}/laps`, {
    signal: options.signal,
  });
}

/** PATCH /api/v1/activities/{id} —— 只提交用户实际改过的字段 */
export interface ActivityPatchInput {
  activity_type?: string;
  title?: string | null;
  note?: string | null;
  avg_hr?: number;
  max_hr?: number;
  distance_m?: number;
  duration_s?: number;
  is_simulated?: boolean;
}

export function patchActivity(
  id: number | string,
  body: ActivityPatchInput,
  options: { signal?: AbortSignal } = {},
): Promise<Activity> {
  return request<Activity>(`/activities/${encodeURIComponent(String(id))}`, {
    method: 'PATCH',
    body,
    signal: options.signal,
  });
}

/** GET /api/v1/activities/{id}/streams —— 采样流（默认 GPS，后端自动抽稀） */
export function getActivityStreams(
  id: number | string,
  params: { type?: 'gps' | 'hr' | 'pace' | 'elev' | 'cadence'; max_points?: number } = {},
  options: { signal?: AbortSignal } = {},
): Promise<ActivityStream> {
  const query = new URLSearchParams();
  if (params.type) query.set('type', params.type);
  if (params.max_points) query.set('max_points', String(params.max_points));
  const search = query.toString();
  return request<ActivityStream>(
    `/activities/${encodeURIComponent(String(id))}/streams${search ? `?${search}` : ''}`,
    { signal: options.signal },
  );
}

/** DELETE /api/v1/activities/{id} —— 软删除（Phase 2 页面接入，此处仅封装） */
export function deleteActivity(
  id: number | string,
  options: { signal?: AbortSignal } = {},
): Promise<void> {
  return request<void>(`/activities/${encodeURIComponent(String(id))}`, {
    method: 'DELETE',
    signal: options.signal,
  });
}


