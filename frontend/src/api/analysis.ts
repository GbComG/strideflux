/**
 * analysis 域：summary / volume / hr-zones / pace / hr / structure 只读接口。
 * 前端只负责格式化与日历槽位映射，不做任何统计聚合。
 */
import { request } from './client';
import type {
  AnalysisDistribution,
  AnalysisFrequency,
  AnalysisHr,
  AnalysisHrZones,
  AnalysisPace,
  AnalysisPaceHr,
  AnalysisPersonalBest,
  AnalysisPerformance,
  AnalysisQuery,
  AnalysisStructure,
  AnalysisSummary,
  AnalysisTrainingLoad,
  AnalysisVolume,
  AnalysisTrend,
  RecoveryAnalysis,
  ThresholdAnalysis,
  TrendMetric,
  TrendWindow,
} from './types';

function toQuery(params: AnalysisQuery & { activity_type?: string }): string {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === '') continue;
    query.set(key, String(value));
  }
  const search = query.toString();
  return search ? `?${search}` : '';
}

export function getAnalysisDistribution(params: AnalysisQuery): Promise<AnalysisDistribution> {
  return request<AnalysisDistribution>('/analysis/distribution' + toQuery(params));
}

/** GET /analysis/personal-best?scope=all|range&as_of=...（实测与估算分离） */
export function getAnalysisPersonalBest(
  params: AnalysisQuery & { scope?: 'all' | 'range' },
): Promise<AnalysisPersonalBest> {
  return request<AnalysisPersonalBest>('/analysis/personal-best' + toQuery(params));
}

/** GET /analysis/training-load?range=90d&as_of=...（自算 AU，区别于厂商负荷） */
export function getAnalysisTrainingLoad(
  params: AnalysisQuery = {},
  options: { signal?: AbortSignal } = {},
): Promise<AnalysisTrainingLoad> {
  return request<AnalysisTrainingLoad>('/analysis/training-load' + toQuery(params), {
    signal: options.signal,
  });
}

/** GET /analysis/threshold?range=90d&as_of=...（配置 LTHR，不冒充实验室/设备实测） */
export function getAnalysisThreshold(
  params: AnalysisQuery = {},
  options: { signal?: AbortSignal } = {},
): Promise<ThresholdAnalysis> {
  return request<ThresholdAnalysis>('/analysis/threshold' + toQuery(params), {
    signal: options.signal,
  });
}

/** GET /analysis/recovery?range=90d（只读 daily_health，不计算恢复分） */
export function getAnalysisRecovery(
  params: AnalysisQuery = {},
  options: { signal?: AbortSignal } = {},
): Promise<RecoveryAnalysis> {
  return request<RecoveryAnalysis>('/analysis/recovery' + toQuery(params), {
    signal: options.signal,
  });
}

/** GET /analysis/performance?range=90d&as_of=...（实测锚点 + 模型预测，预测不等于比赛成绩） */
export function getAnalysisPerformance(
  params: AnalysisQuery = {},
  options: { signal?: AbortSignal } = {},
): Promise<AnalysisPerformance> {
  return request<AnalysisPerformance>('/analysis/performance' + toQuery(params), {
    signal: options.signal,
  });
}

/** GET /analysis/frequency?range=30d&group_by=week|month */
export function getAnalysisFrequency(
  params: AnalysisQuery & { group_by: 'week' | 'month'; activity_type?: string },
): Promise<AnalysisFrequency> {
  return request<AnalysisFrequency>('/analysis/frequency' + toQuery(params));
}

export function getAnalysisPaceHr(params: AnalysisQuery): Promise<AnalysisPaceHr> {
  return request<AnalysisPaceHr>('/analysis/pace-hr' + toQuery(params));
}

export function getAnalysisTrend(
  params: AnalysisQuery & { window: TrendWindow; metric: TrendMetric },
): Promise<AnalysisTrend> {
  return request<AnalysisTrend>('/analysis/trend' + toQuery(params));
}

/** GET /analysis/summary?range=week&as_of=... */
export function getAnalysisSummary(
  params: AnalysisQuery = {},
  options: { signal?: AbortSignal } = {},
): Promise<AnalysisSummary> {
  return request<AnalysisSummary>(`/analysis/summary${toQuery(params)}`, {
    signal: options.signal,
  });
}

/** GET /analysis/volume?range=week&group_by=day&as_of=... */
export function getAnalysisVolume(
  params: AnalysisQuery = {},
  options: { signal?: AbortSignal } = {},
): Promise<AnalysisVolume> {
  return request<AnalysisVolume>(`/analysis/volume${toQuery(params)}`, {
    signal: options.signal,
  });
}

/** GET /analysis/hr-zones?range=30d&as_of=...（基线缺失时后端返回 409） */
export function getAnalysisHrZones(
  params: AnalysisQuery = {},
  options: { signal?: AbortSignal } = {},
): Promise<AnalysisHrZones> {
  return request<AnalysisHrZones>(`/analysis/hr-zones${toQuery(params)}`, {
    signal: options.signal,
  });
}

/** GET /analysis/pace?range=30d&group_by=week（加权配速，后端同源计算） */
export function getAnalysisPace(
  params: AnalysisQuery = {},
  options: { signal?: AbortSignal } = {},
): Promise<AnalysisPace> {
  return request<AnalysisPace>(`/analysis/pace${toQuery(params)}`, { signal: options.signal });
}

/** GET /analysis/hr?range=30d&group_by=week（活动级摘要心率 + 覆盖率） */
export function getAnalysisHr(
  params: AnalysisQuery = {},
  options: { signal?: AbortSignal } = {},
): Promise<AnalysisHr> {
  return request<AnalysisHr>(`/analysis/hr${toQuery(params)}`, { signal: options.signal });
}

/** GET /analysis/structure?range=30d（按运动类型汇总） */
export function getAnalysisStructure(
  params: AnalysisQuery = {},
  options: { signal?: AbortSignal } = {},
): Promise<AnalysisStructure> {
  return request<AnalysisStructure>(`/analysis/structure${toQuery(params)}`, {
    signal: options.signal,
  });
}

