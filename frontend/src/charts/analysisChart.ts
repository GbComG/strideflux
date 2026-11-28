/**
 * B2-T2 分析趋势图配置。
 *
 * 所有序列值来自 AnalysisSlot → VolumeBucket；
 * 缺失槽位使用 null，柱图不画柱、折线 connectNulls=false，不补零、不插值。
 * 配速是后端 weighted 字段，图表只做单位格式化和反向纵轴展示。
 */
import type { EChartsOption } from 'echarts';
import {
  ANALYSIS_METRICS,
  metricBucketValue,
  formatBucketMetricValue,
  formatMetricAxisValue,
  type AnalysisGroupBy,
  type AnalysisMetricKey,
  type AnalysisSlot,
} from '../lib/analysis';
import { formatPercent, EMPTY_VALUE } from '../lib/format';
import { translate } from '../i18n';
import { CHART_PALETTES, type ChartPalette } from '../theme/palette';

function metricLabel(metric: AnalysisMetricKey): string {
  return {
    distance: translate('analysisChart.distanceKm'),
    count: translate('analysisChart.workoutsCount'),
    duration: translate('analysisChart.durationHours'),
    pace: translate('analysisChart.weightedAveragePaceKm'),
    hr: translate('analysisChart.averageHeartRateBpm'),
  }[metric];
}

/** 序列语义色（跨页面同色）：跑量/次数/时长=volume，配速=pace，心率=hr。 */
function metricColor(metric: AnalysisMetricKey, palette: ChartPalette): string {
  if (metric === 'pace') return palette.pace;
  if (metric === 'hr') return palette.hr;
  return palette.volume;
}

function tooltipFormatter(
  params: unknown,
  metric: AnalysisMetricKey,
  slots: AnalysisSlot[],
): string {
  const item = (Array.isArray(params) ? params[0] : params) as { dataIndex?: number } | undefined;
  const index = typeof item?.dataIndex === 'number' ? item.dataIndex : -1;
  const slot = slots[index];
  if (!slot) return EMPTY_VALUE;

  const lines = [slot.fullLabel, translate('analysisChart.metricValue', { label: ANALYSIS_METRICS.find((def) => def.key === metric)?.label ?? '', value: formatBucketMetricValue(metric, slot.bucket) })];

  if (slot.bucket) {
    lines.push(translate('analysisChart.backendActivitySample', { activity_count: slot.bucket.activity_count }));
    if (metric === 'hr') {
      lines.push(translate('analysisChart.activityLevelSummaryCoverage', { v1: formatPercent(slot.bucket.hr_coverage) }));
    }
  } else {
    lines.push(translate('analysisChart.noBackendBucketPeriod'));
  }
  return lines.join('<br/>');
}

function axisLabelFormatter(metric: AnalysisMetricKey): (value: unknown) => string {
  return (value: unknown) => formatMetricAxisValue(metric, Number(value));
}

export function buildAnalysisChartOption(
  metric: AnalysisMetricKey,
  slots: AnalysisSlot[],
  groupBy: AnalysisGroupBy,
  palette: ChartPalette = CHART_PALETTES.dark,
): EChartsOption {
  const color = metricColor(metric, palette);
  const definition = ANALYSIS_METRICS.find((item) => item.key === metric) ?? ANALYSIS_METRICS[0];
  const isBar = definition.chart === 'bar';
  const isPace = definition.chart === 'line-inverse';
  const data = slots.map((slot) => metricBucketValue(slot.bucket, metric));

  const series: EChartsOption['series'] = [
    {
      name: metricLabel(metric),
      type: isBar ? 'bar' : 'line',
      data,
      connectNulls: false,
      showSymbol: true,
      symbol: 'circle',
      symbolSize: isBar ? 0 : 5,
      barMaxWidth: 28,
      itemStyle: isBar
        ? { color, opacity: 0.9, borderRadius: [4, 4, 0, 0] }
        : { color },
      lineStyle: isBar ? undefined : { color, width: 2 },
      emphasis: {
        focus: 'series',
        itemStyle: { color },
      },
    },
  ];

  return {
    animation: true,
    animationDuration: 200,
    animationDurationUpdate: 200,
    animationEasing: 'cubicOut',
    aria: { enabled: true },
    grid: {
      left: 48,
      right: 20,
      top: 20,
      bottom: groupBy === 'day' ? 44 : 28,
      containLabel: false,
    },
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: isBar ? 'shadow' : 'line' },
      formatter: (params: unknown) => tooltipFormatter(params, metric, slots),
    },
    xAxis: {
      type: 'category',
      data: slots.map((slot) => slot.label),
      boundaryGap: isBar,
      axisLabel: {
        interval: 'auto',
        rotate: groupBy === 'day' ? 45 : 0,
        hideOverlap: true,
      },
      axisTick: { show: false },
    },
    yAxis: {
      type: 'value',
      name: definition.unit,
      nameTextStyle: { color: palette.inkMuted, fontSize: 11 },
      inverse: isPace,
      scale: !isBar || metric === 'duration',
      axisLabel: { formatter: axisLabelFormatter(metric) },
      splitLine: { show: true, lineStyle: { color: palette.line, type: 'dashed', width: 1 } },
    },
    series,
  };
}
