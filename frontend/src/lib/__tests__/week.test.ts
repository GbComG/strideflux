import { describe, expect, it } from 'vitest';
import { buildWeekSlots } from '../week';
import { summaryFixture, volumeFixture } from '../../test/fixtures';

describe('C1 七日日历槽位映射', () => {
  it('始终生成 7 个连续本地日期', () => {
    const slots = buildWeekSlots(
      summaryFixture.range_start_local,
      summaryFixture.as_of_local,
      summaryFixture.timezone,
      volumeFixture.buckets,
    );
    expect(slots).toHaveLength(7);
    expect(slots.map((slot) => slot.dateKey)).toEqual([
      '2026-11-16',
      '2026-11-17',
      '2026-11-18',
      '2026-11-19',
      '2026-11-20',
      '2026-11-21',
      '2026-11-22',
    ]);
  });

  it('有桶日期显示实际值，无桶已发生日期显示无活动', () => {
    const slots = buildWeekSlots(
      summaryFixture.range_start_local,
      summaryFixture.as_of_local,
      summaryFixture.timezone,
      volumeFixture.buckets,
    );
    expect(slots[0]?.kind).toBe('recorded');
    expect(slots[0]?.bucket?.total_distance_m).toBe(5000);
    expect(slots[1]?.kind).toBe('no_activity');
    expect(slots[1]?.bucket).toBeNull();
  });

  it('未来日期不生成柱，今天只高亮当天', () => {
    const slots = buildWeekSlots(
      summaryFixture.range_start_local,
      summaryFixture.as_of_local,
      summaryFixture.timezone,
      volumeFixture.buckets,
    );
    expect(slots[2]?.isToday).toBe(true);
    expect(slots[3]?.kind).toBe('future');
    expect(slots[6]?.kind).toBe('future');
    expect(slots.filter((slot) => slot.isToday)).toHaveLength(1);
  });

  it('同一日期只映射一次，不把重复桶叠加', () => {
    const duplicate = [...volumeFixture.buckets, { ...volumeFixture.buckets[0]!, total_distance_m: 99999 }];
    const slots = buildWeekSlots(
      summaryFixture.range_start_local,
      summaryFixture.as_of_local,
      summaryFixture.timezone,
      duplicate,
    );
    expect(slots[0]?.bucket?.total_distance_m).toBe(5000);
  });

  it('无效时区返回空槽位，交由页面展示错误态', () => {
    const slots = buildWeekSlots(
      summaryFixture.range_start_local,
      summaryFixture.as_of_local,
      'Invalid/Zone',
      volumeFixture.buckets,
    );
    expect(slots).toEqual([]);
  });
});
