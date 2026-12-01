/** 训练资产 API：浏览计划/日志，并确认计划版本生效。 */
import { request } from './client';

export interface AssetPlanSummary {
  plan_id: string;
  latest: number;
  versions: number;
}

export interface AssetSnapshot {
  root: string;
  plans: AssetPlanSummary[];
  logs: string[];
  reviews: Record<string, string[]>;
  body_metrics: boolean;
}

export interface PlanSession {
  day: string;
  kind: string;
  distance_km?: number;
  intensity?: string;
  hr_cap?: number;
}

export interface PlanWeek {
  week_type?: string;
  sessions?: PlanSession[];
}

export interface PlanVersionContent {
  plan_id: string;
  version: number;
  modified_at: string;
  reason: string;
  diff_summary: string;
  confirmed_by_user: boolean;
  effective_from: string | null;
  weeks?: PlanWeek[];
  [key: string]: unknown;
}

export function getTrainingAssets(options: { signal?: AbortSignal } = {}): Promise<AssetSnapshot> {
  return request<AssetSnapshot>('/training/assets', { signal: options.signal });
}

export function getTrainingPlan(
  planId: string, version?: number, options: { signal?: AbortSignal } = {},
): Promise<PlanVersionContent> {
  const query = version ? `?version=${version}` : '';
  return request<PlanVersionContent>(`/training/plans/${encodeURIComponent(planId)}${query}`,
    { signal: options.signal });
}

export interface ConfirmPlanResult {
  plan_id: string;
  version: number;
  confirmed_by_user: boolean;
  effective_from: string;
  message: string;
}

/** 确认生效：后端会生成新的已确认版本，旧版本保留。 */
export function confirmTrainingPlan(
  planId: string, version: number, effectiveFrom: string,
  options: { signal?: AbortSignal } = {},
): Promise<ConfirmPlanResult> {
  return request<ConfirmPlanResult>(`/training/plans/${encodeURIComponent(planId)}/confirm`, {
    method: 'POST',
    body: { version, effective_from: effectiveFrom },
    signal: options.signal,
  });
}

export function getTrainingLog(month: string, options: { signal?: AbortSignal } = {}): Promise<{ month: string; markdown: string }> {
  return request<{ month: string; markdown: string }>(`/training/logs/${encodeURIComponent(month)}`,
    { signal: options.signal });
}

export type ReviewKind = 'weekly' | 'monthly' | 'cycle';

export interface ReviewDetail {
  kind: ReviewKind;
  review_id: string;
  markdown: string;
  payload: Record<string, unknown> | null;
}

export function listTrainingReviews(
  kind: ReviewKind, options: { signal?: AbortSignal } = {},
): Promise<{ kind: ReviewKind; items: string[] }> {
  return request<{ kind: ReviewKind; items: string[] }>(`/training/reviews/${kind}`, { signal: options.signal });
}

export function getTrainingReview(
  kind: ReviewKind, reviewId: string, options: { signal?: AbortSignal } = {},
): Promise<ReviewDetail> {
  return request<ReviewDetail>(
    `/training/reviews/${kind}/${encodeURIComponent(reviewId)}`, { signal: options.signal },
  );
}
