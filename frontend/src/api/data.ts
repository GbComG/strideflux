/**
 * 数据管理 · 导入（预览 + 执行）与导出
 *
 * 前端不解析文件、不换算数值：解析/换算/问题判定/去重全部在后端完成。
 */
import { API_BASE_URL, ApiError, request, requestForm } from './client';
import { translate } from '../i18n';

export type IssueLevel = 'error' | 'warning' | 'info';

export interface ImportIssue {
  /** 数据行序号（1 起，不含表头）；0 = 文件级 */
  row: number;
  field: string;
  level: IssueLevel;
  message: string;
}

export interface ImportPreview {
  detected_format: string;
  encoding: string;
  total_rows: number;
  /** canonical → 来源列名 */
  mapping: Record<string, string>;
  /** 前 N 行原始值（原列名） */
  sample_rows: Array<Record<string, unknown>>;
  issues: ImportIssue[];
}

export type DistanceUnit = 'm' | 'km' | 'mi';

export interface ImportMappingParam {
  /** canonical → 来源列名；空字符串表示取消该字段的自动映射 */
  fields?: Record<string, string>;
  units?: { distance?: DistanceUnit };
  tz_offset_min?: number;
}

export interface PreviewImportInput {
  file: File;
  format?: 'csv' | 'json';
  mapping?: ImportMappingParam;
}

/** 预览可映射字段（与后端 SUPPORTED_CANONICAL 一致；顺序即界面顺序） */
export const CANONICAL_FIELDS = [
  { key: 'started_at', get label() { return translate('apiData.fieldStartedAt'); }, required: true },
  { key: 'activity_type', get label() { return translate('apiData.fieldActivityType'); }, required: false },
  { key: 'distance_m', get label() { return translate('apiData.fieldDistance'); }, required: true },
  { key: 'duration_s', get label() { return translate('apiData.fieldDuration'); }, required: true },
  { key: 'avg_hr', get label() { return translate('apiData.fieldAvgHr'); }, required: false },
  { key: 'max_hr', get label() { return translate('apiData.fieldMaxHr'); }, required: false },
  { key: 'avg_pace_s_per_km', get label() { return translate('apiData.fieldAvgPace'); }, required: false },
  { key: 'title', get label() { return translate('apiData.fieldTitle'); }, required: false },
  { key: 'note', get label() { return translate('apiData.fieldNote'); }, required: false },
] as const;

export type CanonicalFieldKey = (typeof CANONICAL_FIELDS)[number]['key'];

/** 从预览样例行推出表头（未映射列 = 表头 - 映射值） */
export function headersOf(preview: ImportPreview): string[] {
  const seen: string[] = [];
  for (const row of preview.sample_rows) {
    for (const key of Object.keys(row)) {
      if (!seen.includes(key)) seen.push(key);
    }
  }
  return seen;
}

export function previewImport(input: PreviewImportInput): Promise<ImportPreview> {
  const form = new FormData();
  form.append('file', input.file, input.file.name);
  if (input.format) form.append('format', input.format);
  if (input.mapping) form.append('mapping', JSON.stringify(input.mapping));
  return requestForm<ImportPreview>('/data/import/preview', form, { timeoutMs: 30_000 });
}

export interface ImportErrorItem {
  row: number;
  message: string;
}

export interface ImportResult {
  sync_job_id: number;
  status: string;
  total: number;
  created: number;
  merged: number;
  skipped: number;
  failed: number;
  errors: ImportErrorItem[];
}

export function executeImport(input: PreviewImportInput): Promise<ImportResult> {
  const form = new FormData();
  form.append('file', input.file, input.file.name);
  if (input.format) form.append('format', input.format);
  if (input.mapping) form.append('mapping', JSON.stringify(input.mapping));
  form.append('dry_run', 'false');
  return requestForm<ImportResult>('/data/import', form, { timeoutMs: 120_000 });
}

/** 下载导出文件（浏览器直接保存；不走 JSON 解析）。 */export async function downloadExport(format: 'csv' | 'json'): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/data/export?format=${format}`);
  if (!response.ok) {
    let message = translate('apiData.exportFailedHttp', { status: response.status });
    try {
      const body = (await response.json()) as { message?: string };
      if (body.message) message = body.message;
    } catch {
      // 非 JSON 错误体：保留状态码提示
    }
    throw new ApiError({ code: 'EXPORT_FAILED', message, http_status: response.status });
  }
  const blob = await response.blob();
  const disposition = response.headers.get('content-disposition') ?? '';
  const matched = /filename="?([^"]+)"?/.exec(disposition);
  const filename = matched?.[1] ?? `runnerdata-activities.${format}`;
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}

export { ApiError };

export interface QualityTypeCount {
  activity_type: string;
  count: number;
}

export interface QualityReport {
  total: number;
  missing_avg_hr: number;
  missing_max_hr: number;
  invalid_hr: number;
  zero_distance: number;
  first_started_at: string | null;
  last_started_at: string | null;
  by_type: QualityTypeCount[];
}

export function getDataQuality(includeSimulated = false): Promise<QualityReport> {
  const query = includeSimulated ? '?include_simulated=true' : '';
  return request<QualityReport>(`/data/quality${query}`);
}


