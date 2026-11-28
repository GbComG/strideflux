/**
 * profile 域：身体指标与心率基线（GET/PUT /profile/me）。
 * 口径与后端 schemas/user.py::ProfileIn/ProfileOut 逐字段对齐；
 * 前端不计算心率区间，只负责读取、编辑与回传，区间边界由后端 hr_zones 服务生成。
 */
import { request } from './client';
import type { Profile, ProfileUpdate } from './types';

/** GET /api/v1/profile/me —— 身体指标、心率基线与展示偏好 */
export function getProfile(options: { signal?: AbortSignal } = {}): Promise<Profile> {
  return request<Profile>('/profile/me', { signal: options.signal });
}

/** PUT /api/v1/profile/me —— 部分字段更新；空数值字段省略，不清空已存值 */
export function updateProfile(payload: ProfileUpdate): Promise<Profile> {
  return request<Profile>('/profile/me', { method: 'PUT', body: payload });
}
