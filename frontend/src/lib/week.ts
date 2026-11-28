/**
 * C1 七日日历槽位映射。
 *
 * 这是“日期映射”，不是统计计算：
 * - 从 range_start_local 生成 7 个本地日历日期；
 * - 用 as_of + timezone 标记今天/未来；
 * - 用 volume.buckets 的本地日期填充有活动的槽位；
 * - 空槽标记“无”，未来槽位标记“未来”，不补零、不预测、不聚合。
 */
import type { VolumeBucket } from '../api/types';
import { addDaysToDateKey, dateKeyInTimeZone, formatWeekday } from './format';

export type WeekSlotKind = 'recorded' | 'no_activity' | 'future';

export interface WeekSlot {
  dateKey: string;
  weekday: string;
  dayNumber: string;
  kind: WeekSlotKind;
  isToday: boolean;
  bucket: VolumeBucket | null;
}

/**
 * 返回固定 7 个槽位；无法解析时区/日期时返回空数组，由调用方展示错误态。
 * 不在这里对桶值做加法或补零。
 */
export function buildWeekSlots(
  rangeStartLocal: string,
  asOfLocal: string,
  timeZone: string,
  buckets: VolumeBucket[],
): WeekSlot[] {
  const startKey = dateKeyInTimeZone(rangeStartLocal, timeZone);
  const asOfKey = dateKeyInTimeZone(asOfLocal, timeZone);
  if (!startKey || !asOfKey) return [];

  const bucketByDate = new Map<string, VolumeBucket>();
  for (const bucket of buckets) {
    // 桶标签已经是用户本地日 YYYY-MM-DD；只接受严格日期格式，避免错位。
    // 若后端意外返回重复日期，保留第一条并拒绝后写覆盖，避免一个槽位被重复计值。
    if (/^\d{4}-\d{2}-\d{2}$/.test(bucket.bucket) && !bucketByDate.has(bucket.bucket)) {
      bucketByDate.set(bucket.bucket, bucket);
    }
  }

  return Array.from({ length: 7 }).map((_, index) => {
    const dateKey = addDaysToDateKey(startKey, index);
    const isFuture = dateKey > asOfKey;
    const bucket = bucketByDate.get(dateKey) ?? null;
    return {
      dateKey,
      weekday: formatWeekday(dateKey),
      dayNumber: dateKey.slice(8, 10),
      kind: isFuture ? 'future' : bucket ? 'recorded' : 'no_activity',
      isToday: dateKey === asOfKey,
      bucket,
    };
  });
}

