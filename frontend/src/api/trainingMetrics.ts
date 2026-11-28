/**
 * T10 Garmin 原生训练负荷 / 训练状态（只读）。
 * 字段与 docs/contracts/openapi.yaml 的 TrainingLoadResponse / TrainingStatusResponse 对齐；
 * 前端不计算 ACWR、不补零、不生成训练建议。
 */
import { request } from './client';

export type TrainingMetricStatus = 'ok' | 'insufficient_data' | 'empty';

export interface TrainingMetricUnits {
  acute_load: string | null;
  chronic_load: string | null;
  load_ratio: string | null;
  acwr_percent: string | null;
}

export interface TrainingLoadDay {
  date: string;
  source_type: string;
  data_source_id: number | null;
  acute_load: number | null;
  chronic_load: number | null;
  load_ratio: number | null;
  acwr_status: string | null;
  acwr_percent: number | null;
  optimal_chronic_load_min: number | null;
  optimal_chronic_load_max: number | null;
  units: TrainingMetricUnits;
  missing_fields: string[];
  fetched_at: string | null;
}

export interface TrainingLoadResponse {
  status: TrainingMetricStatus;
  start_date: string;
  end_date: string;
  source_type: string;
  data_source_id: number | null;
  days: TrainingLoadDay[];
  missing_reason: string | null;
}

export interface TrainingStatusValue {
  date: string;
  source_type: string;
  data_source_id: number | null;
  raw_status_code: number | string | null;
  raw_status_name: string | null;
  feedback: string | null;
  missing_fields: string[];
  fetched_at: string | null;
}

export interface TrainingStatusResponse {
  status: TrainingMetricStatus;
  date: string;
  source_type: string;
  data_source_id: number | null;
  value: TrainingStatusValue | null;
  missing_reason: string | null;
}

export function getTrainingLoad(
  params: { start_date: string; end_date: string },
  options: { signal?: AbortSignal } = {},
): Promise<TrainingLoadResponse> {
  const query = new URLSearchParams({
    start_date: params.start_date,
    end_date: params.end_date,
  });
  return request<TrainingLoadResponse>(`/training-metrics/load?${query.toString()}`, {
    signal: options.signal,
  });
}

export function getTrainingStatus(
  date: string,
  options: { signal?: AbortSignal } = {},
): Promise<TrainingStatusResponse> {
  return request<TrainingStatusResponse>(
    `/training-metrics/status?date=${encodeURIComponent(date)}`,
    { signal: options.signal },
  );
}
