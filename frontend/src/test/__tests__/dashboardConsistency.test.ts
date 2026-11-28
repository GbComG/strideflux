import { describe, expect, it } from 'vitest';
import { dateKeyInTimeZone } from '../../lib/format';
import { buildWeekSlots } from '../../lib/week';
import { activitiesFixture, summaryFixture, volumeFixture } from '../../test/fixtures';

describe('Dashboard 数据一致性夹具', () => {
  it('每日桶距离合计与摘要周总距离一致', () => {
    const sum = volumeFixture.buckets.reduce((total, bucket) => total + bucket.total_distance_m, 0);
    expect(sum).toBe(summaryFixture.total_distance_m);
  });

  it('未来日期没有实际桶', () => {
    const asOf = dateKeyInTimeZone(summaryFixture.as_of_local, summaryFixture.timezone);
    expect(asOf).toBe('2026-11-18');
    expect(volumeFixture.buckets.every((bucket) => bucket.bucket <= asOf!)).toBe(true);
  });

  it('最近活动不超过页面请求的 5 条', () => {
    expect(activitiesFixture.items).toHaveLength(2);
    expect(activitiesFixture.items.length).toBeLessThanOrEqual(activitiesFixture.page_size);
  });

  it('覆盖率使用后端字段，不由前端重算', () => {
    expect(summaryFixture.hr_coverage).toBe(0.75);
    expect(summaryFixture.hr_valid_duration_s).toBe(3600);
    expect(summaryFixture.total_elapsed_s).toBe(4800);
  });

  it('七日槽位不重复映射同一日期', () => {
    const slots = buildWeekSlots(
      summaryFixture.range_start_local,
      summaryFixture.as_of_local,
      summaryFixture.timezone,
      volumeFixture.buckets,
    );
    expect(new Set(slots.map((slot) => slot.dateKey)).size).toBe(7);
  });

  it('时区转换不造成日期错位', () => {
    expect(dateKeyInTimeZone('2026-11-18T14:59:00Z', 'Asia/Tokyo')).toBe('2026-11-18');
    expect(dateKeyInTimeZone('2026-11-18T15:00:00Z', 'Asia/Tokyo')).toBe('2026-11-19');
  });
});
