/**
 * 业务域：训练分析（analysis）
 * B2-T2 已接入 B1 冻结的 summary / volume 两个真实 GET；
 * 计算口径全部在后端（docs/02 §9），前端不做统计聚合或指标推导。
 */
export const ANALYSIS_DOMAIN = 'analysis' as const;
export const ANALYSIS_IMPLEMENTED_IN = 'Phase 2' as const;

/** 已接入的真实端点 */
export const ANALYSIS_ENDPOINTS = [
  'GET /api/v1/analysis/summary',
  'GET /api/v1/analysis/volume',
] as const;

/** 计划中的扩展端点（仍为后端 501，不在本页伪造） */
export const ANALYSIS_PENDING_ENDPOINTS = [
  'GET /api/v1/analysis/hr-zones',
  'GET /api/v1/analysis/pace',
  'GET /api/v1/analysis/hr',
] as const;

export type AnalysisEndpoint = (typeof ANALYSIS_ENDPOINTS)[number];
