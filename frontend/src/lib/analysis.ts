/**
 * B2-T2 分析页的纯映射层：
 * - 周期选项与指标定义；
 * - 后端 VolumeBucket 到本地周期槽位的日期映射（不补零、不聚合）；
 * - 计算上一周期请求边界（日期导航，不做统计计算）；
 * - Summary / VolumeBucket 字段到展示单位的格式化。
 *
 * 统计数据只来自 /analysis/summary 与 /analysis/volume；
 * 这里不存在求和、加权、变化率或训练指标推导。
 */
import type { AnalysisSummary, AnalysisVolume, VolumeBucket } from '../api/types';
import { getLocale, translate } from '../i18n';
import {
  EMPTY_VALUE,
  addDaysToDateKey,
  dateKeyInTimeZone,
  formatCount,
  formatDecimal,
  formatDistanceMeters,
  formatDuration,
  formatHeartRate,
  formatPace,
  zonedMidnightIso,
} from './format';

export type AnalysisRangeKey = 'year' | '90d' | 'month' | '12m';
export type AnalysisGroupBy = 'month' | 'week' | 'day' | 'year';
export type AnalysisMetricKey = 'distance' | 'count' | 'duration' | 'pace' | 'hr';

/** 月份标签随语言（zh-CN：11月 / 2026年11月；en-US：Nov / Nov 2026）；固定 UTC，不受浏览器时区影响。 */
function monthLabel(year: number, month: number, withYear: boolean): string {
  return new Intl.DateTimeFormat(getLocale(), {
    ...(withYear ? { year: 'numeric' as const } : {}),
    month: 'short',
    timeZone: 'UTC',
  }).format(new Date(Date.UTC(year, month - 1, 1)));
}

export interface AnalysisRangeOption {
  key: AnalysisRangeKey;
  label: string;
  groupBy: AnalysisGroupBy;
  bucketLabel: string;
}

export const ANALYSIS_RANGES: readonly AnalysisRangeOption[] = [
  { key: 'year', get label() { return translate('analysisLib.rangeYear'); }, groupBy: 'month', get bucketLabel() { return translate('analysisLib.bucketMonth'); } },
  { key: '12m', get label() { return translate('analysisLib.range12m'); }, groupBy: 'month', get bucketLabel() { return translate('analysisLib.bucketMonth'); } },
  { key: '90d', get label() { return translate('analysisLib.range90d'); }, groupBy: 'week', get bucketLabel() { return translate('analysisLib.bucketWeek'); } },
  { key: 'month', get label() { return translate('analysisLib.rangeMonth'); }, groupBy: 'day', get bucketLabel() { return translate('analysisLib.bucketDay'); } },
];

export interface AnalysisMetricDefinition {
  key: AnalysisMetricKey;
  label: string;
  unit: string;
  chart: 'bar' | 'line-inverse' | 'line';
  /** 只引用后端实际字段，不在此处新增计算公式。 */
  field: string;
  source: string;
  note: string;
}

export const ANALYSIS_METRICS: readonly AnalysisMetricDefinition[] = [
  {
    key: 'distance',
    get label() { return translate('analysisLib.distanceLabel'); },
    unit: 'km',
    chart: 'bar',
    field: 'total_distance_m',
    source: '/analysis/volume → buckets[].total_distance_m',
    get note() { return translate('analysisLib.distanceNote'); },
  },
  {
    key: 'count',
    get label() { return translate('analysisLib.countLabel'); },
    get unit() { return translate('analysisLib.countUnit'); },
    chart: 'bar',
    field: 'activity_count',
    source: '/analysis/volume → buckets[].activity_count',
    get note() { return translate('analysisLib.countNote'); },
  },
  {
    key: 'duration',
    get label() { return translate('analysisLib.durationLabel'); },
    get unit() { return translate('analysisLib.durationUnit'); },
    chart: 'bar',
    field: 'total_duration_s',
    source: '/analysis/volume → buckets[].total_duration_s',
    get note() { return translate('analysisLib.durationNote'); },
  },
  {
    key: 'pace',
    get label() { return translate('analysisLib.paceLabel'); },
    unit: '/km',
    chart: 'line-inverse',
    field: 'avg_pace_s_per_km',
    source: '/analysis/volume → buckets[].avg_pace_s_per_km',
    get note() { return translate('analysisLib.paceNote'); },
  },
  {
    key: 'hr',
    get label() { return translate('analysisLib.hrLabel'); },
    unit: 'bpm',
    chart: 'line',
    field: 'avg_hr / avg_hr_exact / hr_coverage',
    get source() { return translate('analysisLib.hrSource'); },
    get note() { return translate('analysisLib.hrNote'); },
  },
];

export interface AnalysisSlot {
  key: string;
  label: string;
  fullLabel: string;
  bucket: VolumeBucket | null;
}

function pad2(value: number): string {
  return String(value).padStart(2, '0');
}

function parseDateKey(dateKey: string): Date | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(dateKey);
  if (!match) return null;
  const date = new Date(Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3])));
  return Number.isNaN(date.getTime()) ? null : date;
}

function startOfWeekKey(dateKey: string): string | null {
  const parsed = parseDateKey(dateKey);
  if (!parsed) return null;
  const weekday = parsed.getUTCDay() || 7;
  return addDaysToDateKey(dateKey, 1 - weekday);
}

function isoWeekKey(dateKey: string): string | null {
  const parsed = parseDateKey(dateKey);
  if (!parsed) return null;
  const date = new Date(parsed.getTime());
  const weekday = date.getUTCDay() || 7;
  date.setUTCDate(date.getUTCDate() + 4 - weekday);
  const year = date.getUTCFullYear();
  const yearStart = new Date(Date.UTC(year, 0, 1));
  const week = Math.ceil(((date.getTime() - yearStart.getTime()) / 86400000 + 1) / 7);
  return `${year}-W${pad2(week)}`;
}

function addMonths(monthKey: string, delta: number): string | null {
  const match = /^(\d{4})-(\d{2})$/.exec(monthKey);
  if (!match) return null;
  const date = new Date(Date.UTC(Number(match[1]), Number(match[2]) - 1 + delta, 1));
  if (Number.isNaN(date.getTime())) return null;
  return `${date.getUTCFullYear()}-${pad2(date.getUTCMonth() + 1)}`;
}

function shortDate(dateKey: string): string {
  return dateKey.length >= 10 ? `${dateKey.slice(5, 7)}/${dateKey.slice(8, 10)}` : dateKey;
}

function bucketMap(buckets: VolumeBucket[]): Map<string, VolumeBucket> {
  const result = new Map<string, VolumeBucket>();
  for (const bucket of buckets) {
    // 同一桶只映射一次，避免重复桶覆盖已有值。
    if (!result.has(bucket.bucket)) result.set(bucket.bucket, bucket);
  }
  return result;
}

/**
 * 将后端稀疏桶映射为可绘制的本地周期槽位。
 *
 * 这只是日期骨架：没有活动的桶保持 bucket=null，数值不在这里补零；
 * 前端不从活动列表或其他字段推导缺失值。
 */
export function buildAnalysisSlots(
  volume: AnalysisVolume,
  groupBy: AnalysisGroupBy,
  timeZone: string,
): AnalysisSlot[] {
  const startKey = dateKeyInTimeZone(volume.range_start_local, timeZone);
  const endKey = dateKeyInTimeZone(volume.range_end_local, timeZone);
  if (!startKey || !endKey) return [];

  const byKey = bucketMap(volume.buckets);
  const slots: AnalysisSlot[] = [];

  if (groupBy === 'day') {
    let key = startKey;
    for (let guard = 0; guard < 400 && key <= endKey; guard += 1) {
      slots.push({
        key,
        label: shortDate(key),
        fullLabel: key,
        bucket: byKey.get(key) ?? null,
      });
      key = addDaysToDateKey(key, 1);
    }
    return slots;
  }

  if (groupBy === 'month') {
    let month = startKey.slice(0, 7);
    for (let guard = 0; guard < 120 && month <= endKey.slice(0, 7); guard += 1) {
      const parts = month.split('-');
      slots.push({
        key: month,
        label: monthLabel(Number(parts[0]), Number(parts[1]), false),
        fullLabel: monthLabel(Number(parts[0]), Number(parts[1]), true),
        bucket: byKey.get(month) ?? null,
      });
      const next = addMonths(month, 1);
      if (!next) break;
      month = next;
    }
    return slots;
  }

  if (groupBy === 'year') {
    const startYear = Number(startKey.slice(0, 4));
    const endYear = Number(endKey.slice(0, 4));
    for (let year = startYear; year <= endYear; year += 1) {
      const key = String(year);
      slots.push({ key, label: key, fullLabel: key, bucket: byKey.get(key) ?? null });
    }
    return slots;
  }

  const firstWeek = startOfWeekKey(startKey);
  const lastWeek = startOfWeekKey(endKey);
  if (!firstWeek || !lastWeek) return [];
  let weekStart = firstWeek;
  for (let guard = 0; guard < 80 && weekStart <= lastWeek; guard += 1) {
    const key = isoWeekKey(weekStart);
    if (!key) break;
    const weekEnd = addDaysToDateKey(weekStart, 6);
    slots.push({
      key,
      label: key.slice(5),
      fullLabel: translate('analysisLib.weekFullLabel', { key, start: shortDate(weekStart), end: shortDate(weekEnd) }),
      bucket: byKey.get(key) ?? null,
    });
    weekStart = addDaysToDateKey(weekStart, 7);
  }
  return slots;
}

export interface PreviousPeriodWindow {
  start: string;
  end: string;
  label: string;
}

/**
 * 当前周期 -> 上一完整周期边界。
 * 这里是周期导航，不是统计计算：year/month 取上一自然周期，90d 取前一个 90 天窗口。
 */
export function buildPreviousPeriodWindow(
  summary: AnalysisSummary,
  rangeKey: AnalysisRangeKey,
  timeZone: string,
): PreviousPeriodWindow | null {
  const startKey = dateKeyInTimeZone(summary.range_start_local, timeZone);
  if (!startKey) return null;

  let previousStartKey: string;
  let previousEndKey: string;
  let label: string;

  if (rangeKey === 'year') {
    const year = Number(startKey.slice(0, 4));
    previousStartKey = `${year - 1}-01-01`;
    previousEndKey = `${year}-01-01`;
    label = translate('analysisLib.previousCalendarYear');
  } else if (rangeKey === 'month') {
    const currentMonth = startKey.slice(0, 7);
    const previousMonth = addMonths(currentMonth, -1);
    if (!previousMonth) return null;
    previousStartKey = `${previousMonth}-01`;
    previousEndKey = `${currentMonth}-01`;
    label = translate('analysisLib.previousCalendarMonth');
  } else if (rangeKey === '12m') {
    // 滚动 12 个月：上一周期取紧邻的前 365 天（日期导航，不做统计）。
    previousStartKey = addDaysToDateKey(startKey, -365);
    previousEndKey = startKey;
    label = translate('analysisLib.previous12Months');
  } else {
    previousStartKey = addDaysToDateKey(startKey, -90);
    previousEndKey = startKey;
    label = translate('analysisLib.previous90Days');
  }

  const start = zonedMidnightIso(previousStartKey, timeZone);
  const end = zonedMidnightIso(previousEndKey, timeZone);
  if (!start || !end) return null;
  return { start, end, label };
}

/** 槽位值：缺失桶返回 null，绝不把缺失当成 0。 */
export function metricBucketValue(
  bucket: VolumeBucket | null,
  metric: AnalysisMetricKey,
): number | null {
  if (!bucket) return null;
  switch (metric) {
    case 'distance':
      return bucket.total_distance_m / 1000;
    case 'count':
      return bucket.activity_count;
    case 'duration':
      return bucket.total_duration_s / 3600;
    case 'pace':
      return bucket.avg_pace_s_per_km;
    case 'hr':
      return bucket.avg_hr_exact ?? bucket.avg_hr;
    default:
      return null;
  }
}

/** 当前摘要核心值：无活动时距离/时长/配速/心率显示缺失，不伪装成 0。 */
export function summaryMetricValue(
  summary: AnalysisSummary | null,
  metric: AnalysisMetricKey,
): number | null {
  if (!summary) return null;
  if (summary.activity_count === 0 && metric !== 'count') return null;
  switch (metric) {
    case 'distance':
      return summary.total_distance_m / 1000;
    case 'count':
      return summary.activity_count;
    case 'duration':
      return summary.total_duration_s;
    case 'pace':
      return summary.avg_pace_s_per_km;
    case 'hr':
      return summary.avg_hr_exact ?? summary.avg_hr;
    default:
      return null;
  }
}

export function formatMetricValue(metric: AnalysisMetricKey, value: number | null): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return EMPTY_VALUE;
  switch (metric) {
    case 'distance':
      return `${formatDistanceMeters(value * 1000)} km`;
    case 'count':
      return translate('analysisLib.text', { v1: formatCount(value) });
    case 'duration':
      return formatDuration(value);
    case 'pace':
      return `${formatPace(value)} /km`;
    case 'hr':
      return `${formatHeartRate(value)} bpm`;
    default:
      return EMPTY_VALUE;
  }
}

/**
 * 桶值展示：时长桶在图表中使用小时，但展示仍回到后端原始秒数，
 * 避免把 0.5 小时误当成 0.5 秒。
 */
export function formatBucketMetricValue(
  metric: AnalysisMetricKey,
  bucket: VolumeBucket | null,
): string {
  if (!bucket) return EMPTY_VALUE;
  if (metric === 'duration') return formatDuration(bucket.total_duration_s);
  return formatMetricValue(metric, metricBucketValue(bucket, metric));
}

export function formatMetricAxisValue(metric: AnalysisMetricKey, value: number): string {
  switch (metric) {
    case 'distance':
      return formatDecimal(value, 1);
    case 'count':
      return formatDecimal(value, 0);
    case 'duration':
      return formatDecimal(value, 1);
    case 'pace':
      return formatPace(value);
    case 'hr':
      return formatDecimal(value, 0);
    default:
      return String(value);
  }
}

export function metricAvailable(
  volume: AnalysisVolume | null,
  metric: AnalysisMetricKey,
): boolean {
  if (!volume || volume.buckets.length === 0) return false;
  return volume.buckets.some((bucket) => {
    const value = metricBucketValue(bucket, metric);
    return value !== null && Number.isFinite(value);
  });
}

export function formatPeriodBounds(summary: AnalysisSummary): string {
  return `${summary.range_start_local.slice(0, 10)}–${summary.range_end_local.slice(0, 10)}`;
}
