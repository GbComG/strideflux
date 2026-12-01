import { getLocale, translate } from '../i18n';
import type { MessageKey } from '../i18n';

/**
 * 展示格式化：只做单位与字符串格式化，不重新计算统计指标。
 * 读数格式（配速 m:ss、时长 h:mm:ss、距离 1 位小数）与语言无关；
 * 只有文字部分（星期、来源名、回退标识）按当前语言输出。
 * 时区一律使用后端返回的 IANA timezone，不读取浏览器本地时区。
 */

export const EMPTY_VALUE = '—';
export const UTC_TIME_ZONE = 'UTC';

export interface TimeZoneResolution {
  timeZone: string;
  /** 仅当来源缺失或不是合法 IANA 时区时为 true；回退目标是 UTC，不是浏览器本地时区。 */
  fallback: boolean;
}

/** 校验 IANA 时区；无效值不得静默当成浏览器本地时区。 */
export function isValidIanaTimeZone(value: string | null | undefined): value is string {
  if (!value) return false;
  try {
    new Intl.DateTimeFormat('en-US', { timeZone: value }).format(0);
    return true;
  } catch {
    return false;
  }
}

/** 后端 Summary timezone -> 可安全用于 Intl 的时区；缺失或非法时明确回退 UTC。 */
export function resolveTimeZone(value: string | null | undefined): TimeZoneResolution {
  const candidate = typeof value === 'string' ? value.trim() : '';
  if (candidate && isValidIanaTimeZone(candidate)) {
    return { timeZone: candidate, fallback: false };
  }
  return { timeZone: UTC_TIME_ZONE, fallback: true };
}

/** 页面标签使用同一套回退判定，避免格式化与徽标显示不同时区。 */
export function formatTimeZoneLabel(resolution: TimeZoneResolution): string {
  return resolution.fallback
    ? translate('common.timezone.fallbackSuffix', { timeZone: resolution.timeZone })
    : resolution.timeZone;
}

export function formatDistanceMeters(meters: number | null | undefined): string {
  if (meters === null || meters === undefined || !Number.isFinite(meters)) return EMPTY_VALUE;
  // 距离统一 2 位小数（km），不足补零：0.8 km → "0.80"。
  return formatDecimal(meters / 1000, 2);
}

/**
 * 十进制四舍五入（half-up）定点格式化，全站唯一的数值展示入口。
 *
 * - 舍入规则明确：按 double 的十进制定点展开做 half-up，不用二进制近似决定进位
 *   （避免 `(1.005).toFixed(2) === "1.00"` 这类平台差异）；
 * - 固定小数位补零；整数不显示无意义小数；
 * - 空值/缺失值返回 EMPTY_VALUE，绝不静默变成 0；NaN/Infinity 同样返回 EMPTY_VALUE；
 * - 只影响展示，不修改原始数据（调用方仍持有未舍入的原值）。
 */
export function formatDecimal(value: number | null | undefined, digits: 0 | 1 | 2 | 3): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return EMPTY_VALUE;
  // 量级过大时 toFixed 会退回指数记法（"1e+21"），无法做十进制定点；这类值不是读数，明确返回空值。
  if (Math.abs(value) >= 1e21) return EMPTY_VALUE;
  const negative = value < 0;
  const abs = Math.abs(value);
  // 取足够长的定点展开：double 的有效十进制位数约 17 位，多留 25 位用于判断进位。
  const fixed = abs.toFixed(digits + 25);
  const [whole, fraction = ''] = fixed.split('.');
  const kept = fraction.slice(0, digits).padEnd(digits, '0');
  const next = fraction.charAt(digits) || '0';
  let scaled = BigInt(`${whole}${kept}` || '0');
  if (next >= '5') scaled += 1n;
  const text = scaled.toString().padStart(digits + 1, '0');
  const integerPart = text.slice(0, text.length - digits) || '0';
  const fractionPart = digits > 0 ? `.${text.slice(text.length - digits)}` : '';
  const sign = negative && (integerPart !== '0' || fractionPart.replace('.', '').replace(/0/g, '') !== '')
    ? '-'
    : '';
  return `${sign}${integerPart}${fractionPart}`;
}

/** 训练负荷：整数，四舍五入（56.841018 → "57"）。 */
export function formatTrainingLoad(value: number | null | undefined): string {
  return formatDecimal(value, 0);
}

/** 步频：整数 spm，四舍五入（138.6 → "139"）。 */
export function formatCadence(value: number | null | undefined): string {
  return formatDecimal(value, 0);
}

/** 有氧/无氧训练效果：1 位小数，不足补零（2.400000095 → "2.4"）。 */
export function formatTrainingEffect(value: number | null | undefined): string {
  return formatDecimal(value, 1);
}

/** 平均步幅：2 位小数，不足补零（1.263599975 → "1.26"）。 */
export function formatStrideMeters(value: number | null | undefined): string {
  return formatDecimal(value, 2);
}

export function formatPace(secondsPerKm: number | null | undefined): string {
  if (secondsPerKm === null || secondsPerKm === undefined || !Number.isFinite(secondsPerKm)) {
    return EMPTY_VALUE;
  }
  const safe = Math.max(0, Math.round(secondsPerKm));
  const minutes = Math.floor(safe / 60);
  const seconds = safe % 60;
  return `${minutes}:${String(seconds).padStart(2, '0')}`;
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return EMPTY_VALUE;
  const safe = Math.max(0, Math.round(seconds));
  const hours = Math.floor(safe / 3600);
  const minutes = Math.floor((safe % 3600) / 60);
  const remaining = safe % 60;
  return `${hours}:${String(minutes).padStart(2, '0')}:${String(remaining).padStart(2, '0')}`;
}

export function formatPercent(ratio: number | null | undefined): string {
  if (ratio === null || ratio === undefined || !Number.isFinite(ratio)) return EMPTY_VALUE;
  return `${formatDecimal(ratio * 100, 0)}%`;
}

export function formatHeartRate(bpm: number | null | undefined): string {
  return formatDecimal(bpm, 0);
}

export function formatCount(value: number | null | undefined): string {
  return formatDecimal(value, 0);
}

/** 把 FastAPI detail（数组/对象/字符串）收敛为可读摘要；不把原始结构直接塞给页面。 */
export function summarizeErrorDetail(detail: unknown): string {
  if (detail === null || detail === undefined) return '';
  if (typeof detail === 'string') return detail.trim().slice(0, 300);
  if (Array.isArray(detail)) {
    const messages = detail
      .map((item) => {
        if (!item || typeof item !== 'object') return '';
        const record = item as Record<string, unknown>;
        return typeof record.msg === 'string' ? record.msg.trim() : '';
      })
      .filter(Boolean);
    return messages.join(translate('listSeparator.semicolon')).slice(0, 300);
  }
  if (typeof detail === 'object') {
    const record = detail as Record<string, unknown>;
    if (typeof record.message === 'string') return record.message.trim().slice(0, 300);
    if (typeof record.reason === 'string') return record.reason.trim().slice(0, 300);
  }
  return '';
}

function parseDateOnly(dateKey: string): Date | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(dateKey);
  if (!match) return null;
  const date = new Date(Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3])));
  return Number.isNaN(date.getTime()) ? null : date;
}

function parseInstant(value: string): Date | null {
  // 后端可能返回带时区的时间，也可能返回无时区的 DATETIME；无时区按 UTC 解释，
  // 不交给浏览器本地时区（否则图表与列表可能跨日错位）。
  const hasZone = /(?:Z|[+-]\d{2}:\d{2})$/.test(value);
  const parsed = new Date(hasZone ? value : `${value}Z`);
  return Number.isNaN(parsed.getTime()) ? null : parsed;
}

/** 从 ISO 时间与 IANA 时区取 YYYY-MM-DD；绝不使用浏览器本地时区 */
export function dateKeyInTimeZone(value: string, timeZone: string): string | null {
  const parsed = parseInstant(value);
  if (!parsed) return null;
  const resolved = resolveTimeZone(timeZone);
  // 日历槽位映射对无效时区保持空结果，交由页面错误态处理；不猜测 UTC 日期槽位。
  if (resolved.fallback) return null;
  try {
    const parts = new Intl.DateTimeFormat('en-US', {
      timeZone: resolved.timeZone,
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
    }).formatToParts(parsed);
    const year = parts.find((part) => part.type === 'year')?.value;
    const month = parts.find((part) => part.type === 'month')?.value;
    const day = parts.find((part) => part.type === 'day')?.value;
    if (!year || !month || !day) return null;
    return `${year}-${month}-${day}`;
  } catch {
    return null;
  }
}

interface DateTimeParts {
  date: string;
  time: string;
}

function formatDateTimeParts(value: string, timeZone: string): DateTimeParts | null {
  const parsed = parseInstant(value);
  if (!parsed) return null;
  const resolved = resolveTimeZone(timeZone);
  try {
    const parts = new Intl.DateTimeFormat('en-US', {
      timeZone: resolved.timeZone,
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      hourCycle: 'h23',
    }).formatToParts(parsed);
    const year = parts.find((part) => part.type === 'year')?.value;
    const month = parts.find((part) => part.type === 'month')?.value;
    const day = parts.find((part) => part.type === 'day')?.value;
    const hour = parts.find((part) => part.type === 'hour')?.value;
    const minute = parts.find((part) => part.type === 'minute')?.value;
    if (!year || !month || !day || !hour || !minute) return null;
    return {
      date: `${year}-${month}-${day}`,
      time: `${hour}:${minute}`,
    };
  } catch {
    return null;
  }
}

export function formatDateTimeInTimeZone(value: string | null | undefined, timeZone: string): string {
  if (!value) return EMPTY_VALUE;
  const parts = formatDateTimeParts(value, timeZone);
  return parts ? `${parts.date} ${parts.time}` : EMPTY_VALUE;
}

/** 本地日历日期 -> 指定 IANA 时区午夜对应的 UTC ISO 时间；用于请求自定义周期。 */
export function zonedMidnightIso(dateKey: string, timeZone: string): string | null {
  const parsed = parseDateOnly(dateKey);
  if (!parsed) return null;
  const resolved = resolveTimeZone(timeZone);
  if (resolved.fallback) return null;

  const year = parsed.getUTCFullYear();
  const month = parsed.getUTCMonth();
  const day = parsed.getUTCDate();
  const targetLocalMs = Date.UTC(year, month, day);
  let guess = targetLocalMs;

  try {
    const formatter = new Intl.DateTimeFormat('en-US', {
      timeZone: resolved.timeZone,
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hourCycle: 'h23',
    });

    for (let attempt = 0; attempt < 4; attempt += 1) {
      const parts = formatter.formatToParts(new Date(guess));
      const values = new Map(parts.map((part) => [part.type, part.value]));
      const localMs = Date.UTC(
        Number(values.get('year')),
        Number(values.get('month')) - 1,
        Number(values.get('day')),
        Number(values.get('hour')),
        Number(values.get('minute')),
        Number(values.get('second')),
      );
      if (Number.isNaN(localMs)) return null;
      const delta = targetLocalMs - localMs;
      if (delta === 0) return new Date(guess).toISOString();
      guess += delta;
    }
    return new Date(guess).toISOString();
  } catch {
    return null;
  }
}

export function formatTimeInTimeZone(value: string | null | undefined, timeZone: string): string {
  if (!value) return EMPTY_VALUE;
  const parts = formatDateTimeParts(value, timeZone);
  return parts ? parts.time : EMPTY_VALUE;
}

export function addDaysToDateKey(dateKey: string, days: number): string {
  const parsed = parseDateOnly(dateKey);
  if (!parsed) return dateKey;
  parsed.setUTCDate(parsed.getUTCDate() + days);
  return parsed.toISOString().slice(0, 10);
}

const WEEKDAY_KEYS: MessageKey[] = [
  'common.weekdays.sun',
  'common.weekdays.mon',
  'common.weekdays.tue',
  'common.weekdays.wed',
  'common.weekdays.thu',
  'common.weekdays.fri',
  'common.weekdays.sat',
];

export function formatWeekday(dateKey: string): string {
  const parsed = parseDateOnly(dateKey);
  if (!parsed) return '';
  const key = WEEKDAY_KEYS[parsed.getUTCDay()];
  return key ? translate(key) : '';
}

export function formatDateKey(dateKey: string): string {
  const parsed = parseDateOnly(dateKey);
  if (!parsed) return dateKey;
  return `${parsed.getUTCMonth() + 1}/${parsed.getUTCDate()}`;
}

export function formatDateRange(startKey: string, endKey: string): string {
  return `${formatDateKey(startKey)}–${formatDateKey(endKey)}`;
}

export function formatSource(source: string): string {
  const keys: Record<string, MessageKey> = {
    manual: 'common.sources.manual',
    coros_mcp: 'common.sources.coros_mcp',
    garmin_mcp: 'common.sources.garmin_mcp',
  };
  const key = keys[source];
  // 未登记的来源类型按原样展示，不翻译。
  return key ? translate(key) : source;
}

export function formatActivityType(type: string): string {
  return type || EMPTY_VALUE;
}


/** 按当前语言格式化普通数字（千分位等）；不改变数值精度含义。 */
export function formatLocaleNumber(value: number | null | undefined, options: Intl.NumberFormatOptions = {}, locale?: string): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return EMPTY_VALUE;
  return new Intl.NumberFormat(locale ?? getLocale(), options).format(value);
}
