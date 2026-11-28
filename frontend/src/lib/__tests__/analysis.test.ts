import { describe, expect, it } from 'vitest';
import {
  buildAnalysisSlots,
  buildPreviousPeriodWindow,
  formatMetricValue,
  metricAvailable,
  metricBucketValue,
  summaryMetricValue,
} from '../analysis';
import { volumeFixture, summaryFixture, noActivitySummaryFixture } from '../../test/fixtures';
import { zonedMidnightIso } from '../format';
import type { AnalysisVolume, VolumeBucket } from '../../api/types';

const bucket = (
  label: string,
  distance: number,
  count: number,
  pace: number | null = 360,
  hr: number | null = 145,
): VolumeBucket => ({
  bucket: label,
  bucket_start: `${label}T00:00:00+09:00`,
  bucket_end: `${label}T23:59:59+09:00`,
  total_distance_m: distance,
  activity_count: count,
  total_duration_s: 1800,
  total_elapsed_s: 1900,
  avg_pace_s_per_km: pace,
  avg_hr: hr,
  avg_hr_exact: hr === null ? null : hr + 0.5,
  hr_coverage: hr === null ? null : 0.75,
  status: 'available',
});

describe('B2-T2 分析槽位与数据映射', () => {
  it('year / month 分桶生成完整月份骨架，缺失桶保持 null', () => {
    const yearVolume: AnalysisVolume = {
      ...volumeFixture,
      range: 'year',
      range_start_local: '2026-01-01T00:00:00+09:00',
      range_end_local: '2026-11-19T00:00:00+09:00',
      group_by: 'month',
      buckets: [bucket('2026-03', 10000, 1), bucket('2026-05', 20000, 2)],
    };
    const slots = buildAnalysisSlots(yearVolume, 'month', 'Asia/Tokyo');
    expect(slots.map((slot) => slot.key)).toEqual([
      '2026-01',
      '2026-02',
      '2026-03',
      '2026-04',
      '2026-05',
      '2026-06',
      '2026-07',
      '2026-08',
      '2026-09',
      '2026-10',
      '2026-11',
    ]);
    expect(slots[2]?.bucket?.total_distance_m).toBe(10000);
    expect(slots[0]?.bucket).toBeNull();
    expect(slots[10]?.bucket).toBeNull();
  });

  it('day 分桶只为已有桶提供值，空日期是 null 而不是 0', () => {
    const dayVolume: AnalysisVolume = {
      ...volumeFixture,
      range_start_local: '2026-11-16T00:00:00+09:00',
      range_end_local: '2026-11-19T00:00:00+09:00',
      group_by: 'day',
      buckets: [bucket('2026-11-16', 5000, 1), bucket('2026-11-18', 8000, 1)],
    };
    const slots = buildAnalysisSlots(dayVolume, 'day', 'Asia/Tokyo');
    expect(slots).toHaveLength(4);
    expect(slots[1]?.bucket).toBeNull();
    expect(metricBucketValue(slots[1]?.bucket ?? null, 'distance')).toBeNull();
    expect(metricBucketValue(slots[2]?.bucket ?? null, 'distance')).toBe(8);
  });

  it('week 分桶按周一骨架生成，桶标签使用后端 ISO 周', () => {
    const weekVolume: AnalysisVolume = {
      ...volumeFixture,
      range: '90d',
      range_start_local: '2026-08-22T00:00:00+09:00',
      range_end_local: '2026-11-19T00:00:00+09:00',
      group_by: 'week',
      buckets: [bucket('2026-W34', 12000, 2)],
    };
    const slots = buildAnalysisSlots(weekVolume, 'week', 'Asia/Tokyo');
    expect(slots.length).toBeGreaterThan(10);
    expect(slots[0]?.key).toBe('2026-W34');
    expect(slots[0]?.label).toBe('W34');
    expect(slots[0]?.bucket?.total_distance_m).toBe(12000);
    expect(slots.some((slot) => slot.key === '2026-W46')).toBe(true);
    expect(slots.filter((slot) => slot.bucket === null).length).toBeGreaterThan(0);
  });

  it('无效时区不构造槽位，由页面展示错误态', () => {
    expect(buildAnalysisSlots(volumeFixture, 'day', 'Invalid/Zone')).toEqual([]);
  });
});

describe('B2-T2 Summary 与 VolumeBucket 字段映射', () => {
  it('缺失桶与缺失心率不会变成 0', () => {
    const missing = bucket('2026-11-17', 0, 0, null, null);
    expect(metricBucketValue(null, 'distance')).toBeNull();
    expect(metricBucketValue(missing, 'pace')).toBeNull();
    expect(metricBucketValue(missing, 'hr')).toBeNull();
    expect(formatMetricValue('pace', null)).toBe('—');
  });

  it('真实零值与缺失值保持可区分', () => {
    expect(metricBucketValue(bucket('2026-11-17', 0, 0, 360, 145), 'count')).toBe(0);
    expect(metricBucketValue(null, 'count')).toBeNull();
    expect(formatMetricValue('count', 0)).toBe('0 次');
    expect(formatMetricValue('count', null)).toBe('—');
  });

  it('无活动 Summary 只保留活动次数 0，其他指标显示缺失', () => {
    expect(summaryMetricValue(noActivitySummaryFixture, 'count')).toBe(0);
    expect(summaryMetricValue(noActivitySummaryFixture, 'distance')).toBeNull();
    expect(summaryMetricValue(noActivitySummaryFixture, 'duration')).toBeNull();
    expect(summaryMetricValue(noActivitySummaryFixture, 'pace')).toBeNull();
    expect(summaryMetricValue(noActivitySummaryFixture, 'hr')).toBeNull();
  });

  it('配速/心率桶缺失时标记不可用，距离桶存在时仍可用', () => {
    const volume: AnalysisVolume = {
      ...volumeFixture,
      buckets: [bucket('2026-11-16', 5000, 1, null, null)],
    };
    expect(metricAvailable(volume, 'distance')).toBe(true);
    expect(metricAvailable(volume, 'pace')).toBe(false);
    expect(metricAvailable(volume, 'hr')).toBe(false);
  });
});

describe('B2-T2 上一周期边界', () => {
  it('year 使用上一自然年，month 使用上一自然月', () => {
    const yearWindow = buildPreviousPeriodWindow(summaryFixture, 'year', 'Asia/Tokyo');
    const monthSummary = {
      ...summaryFixture,
      range_start_local: '2026-11-01T00:00:00+09:00',
      range_end_local: '2026-11-19T00:00:00+09:00',
    };
    const monthWindow = buildPreviousPeriodWindow(monthSummary, 'month', 'Asia/Tokyo');

    expect(yearWindow).toMatchObject({
      start: '2024-12-31T15:00:00.000Z',
      end: '2025-12-31T15:00:00.000Z',
      label: '上一自然年',
    });
    expect(monthWindow).toMatchObject({
      start: '2026-09-30T15:00:00.000Z',
      end: '2026-10-31T15:00:00.000Z',
      label: '上一自然月',
    });
  });

  it('90d 使用当前起点之前的完整 90 天窗口', () => {
    const summary = {
      ...summaryFixture,
      range_start_local: '2026-08-22T00:00:00+09:00',
      range_end_local: '2026-11-19T00:00:00+09:00',
    };
    const window = buildPreviousPeriodWindow(summary, '90d', 'Asia/Tokyo');
    expect(window?.label).toBe('前 90 天');
    expect(window?.start).toBe('2026-05-23T15:00:00.000Z');
    expect(window?.end).toBe('2026-08-21T15:00:00.000Z');
  });

  it('本地午夜转换为 UTC，不依赖浏览器本地时区', () => {
    expect(zonedMidnightIso('2026-11-19', 'Asia/Tokyo')).toBe('2026-11-18T15:00:00.000Z');
    expect(zonedMidnightIso('2026-11-19', 'UTC')).toBe('2026-11-19T00:00:00.000Z');
    expect(zonedMidnightIso('2026-11-19', 'Invalid/Zone')).toBeNull();
  });
});
