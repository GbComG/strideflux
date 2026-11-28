/**
 * 业务域：数据源管理（sources）
 * Phase 1 仅声明域边界；凭证只在后端加密保存，前端只显示掩码提示。
 */
export { } from '../../api/types';
export type { DataSource, DataSourceStatus, SourceType } from '../../api/types';

export const SOURCES_DOMAIN = 'sources' as const;
export const SOURCES_IMPLEMENTED_IN = 'Phase 2' as const;

export const SOURCES_ENDPOINTS = [
  'GET /api/v1/sources',
  'POST /api/v1/sources/{id}/test',
  'GET /api/v1/sources/{id}/capabilities',
  'POST /api/v1/sources/{id}/sync',
  'GET /api/v1/sources/{id}/sync-jobs',
] as const;

export type SourcesEndpoint = (typeof SOURCES_ENDPOINTS)[number];


