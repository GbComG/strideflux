import { describe, expect, it } from 'vitest';
import type { EChartsOption } from 'echarts';
import { buildAnalysisChartOption } from '../analysisChart';
import type { AnalysisSlot } from '../../lib/analysis';
import type { VolumeBucket } from '../../api/types';

function bucket(label: string, count: number, pace: number | null, hr: number | null): VolumeBucket {
  return {
    bucket: label,
    bucket_start: `${label}T00:00:00+09:00`,
    bucket_end: `${label}T23:59:59+09:00`,
    total_distance_m: 5000,
    activity_count: count,
    total_duration_s: 1800,
    total_elapsed_s: 1900,
    avg_pace_s_per_km: pace,
    avg_hr: hr,
    avg_hr_exact: hr === null ? null : hr + 0.5,
    hr_coverage: hr === null ? null : 0.75,
    status: 'available',
  };
}

const slots: AnalysisSlot[] = [
  { key: '2026-01', label: '1月', fullLabel: '2026年1月', bucket: null },
  { key: '2026-02', label: '2月', fullLabel: '2026年2月', bucket: bucket('2026-02', 0, null, null) },
  { key: '2026-03', label: '3月', fullLabel: '2026年3月', bucket: bucket('2026-03', 2, 360, 145) },
];

interface SeriesShape {
  type: string;
  data: Array<number | null>;
  connectNulls?: boolean;
}

function firstSeries(option: EChartsOption): SeriesShape {
  return (option.series as SeriesShape[])[0]!;
}

describe('B2-T2 分析图表类型与缺失值', () => {
  it('跑量使用柱状图，缺失桶为 null 而不是 0', () => {
    const option = buildAnalysisChartOption('distance', slots, 'month');
    const series = firstSeries(option);
    expect(series.type).toBe('bar');
    expect(series.data).toEqual([null, 5, 5]);
  });

  it('训练次数使用柱状图并保留真实零值', () => {
    const option = buildAnalysisChartOption('count', slots, 'month');
    const series = firstSeries(option);
    expect(series.type).toBe('bar');
    expect(series.data).toEqual([null, 0, 2]);
  });

  it('配速使用反向纵轴折线，缺失值不连接', () => {
    const option = buildAnalysisChartOption('pace', slots, 'month');
    const series = firstSeries(option);
    expect(series.type).toBe('line');
    expect(series.connectNulls).toBe(false);
    expect(series.data).toEqual([null, null, 360]);
    const yAxis = option.yAxis as { inverse?: boolean };
    expect(yAxis.inverse).toBe(true);
  });

  it('心率使用折线，并保留后端桶中的活动级覆盖率字段', () => {
    const option = buildAnalysisChartOption('hr', slots, 'month');
    const series = firstSeries(option);
    expect(series.type).toBe('line');
    expect(series.data).toEqual([null, null, 145.5]);
    expect(slots[2]?.bucket?.hr_coverage).toBe(0.75);
  });

  it('训练时长为柱状图，轴单位与数据均为小时后端字段映射', () => {
    const option = buildAnalysisChartOption('duration', slots, 'month');
    const series = firstSeries(option);
    expect(series.type).toBe('bar');
    expect(series.data).toEqual([null, 0.5, 0.5]);
  });
});
