/**
 * 业务域：数据管理（data）
 * 职责边界：解析、映射、校验、去重全部在后端；前端只做上传、映射确认与结果展示。
 * P2-T1 已实现：导入预览（POST /data/import/preview）与任务查询（GET /data/import/{task}）。
 */
export const DATA_DOMAIN = 'data' as const;
export const DATA_IMPLEMENTED_IN = 'Phase 2' as const;

export const DATA_ENDPOINTS = [
  'POST /api/v1/data/import/preview',
  'POST /api/v1/data/import',
  'GET /api/v1/data/import/{task}',
  'GET /api/v1/data/export',
  'GET /api/v1/data/quality',
] as const;

export type DataEndpoint = (typeof DATA_ENDPOINTS)[number];


