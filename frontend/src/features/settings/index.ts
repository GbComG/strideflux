/**
 * 业务域：系统设置（settings）
 * Phase 1 仅声明域边界；偏好在后端持久化，LLM 密钥由后端加密保存，前端不回传明文。
 */
export const SETTINGS_DOMAIN = 'settings' as const;
export const SETTINGS_IMPLEMENTED_IN = 'Phase 2' as const;

export const SETTINGS_ENDPOINTS = [
  'GET /api/v1/settings',
  'PUT /api/v1/settings',
  'GET /api/v1/profile/me',
  'PUT /api/v1/profile/me',
] as const;

export type SettingsEndpoint = (typeof SETTINGS_ENDPOINTS)[number];


