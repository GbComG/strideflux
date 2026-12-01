/**
 * 采样流折线图配置：数据只来自 `/activities/{id}/streams?type=hr|pace`。
 * 单位按 docs/02 §2 归一：心率 bpm、配速 秒/公里、海拔 米。
 * 缺失 value 的点不连线（connectNulls=false），前端不插值、不平滑。
 */
import type { EChartsOption } from 'echarts';
import type { TrackPoint } from '../api/types';
import { EMPTY_VALUE, formatCadence, formatDecimal, formatDuration, formatHeartRate } from '../lib/format';
import { translate } from '../i18n';
import { CHART_PALETTES, type ChartPalette } from '../theme/palette';

export type StreamKind = 'hr' | 'pace' | 'elev' | 'cadence';

/** 单位与轴方向与语言无关；标签随当前语言在渲染期解析。配速轴反向（向上更快）。 */
const STREAM_UNITS: Record<StreamKind, { unit: string; inverse: boolean }> = {
  hr: { unit: 'bpm', inverse: false },
  pace: { unit: '/km', inverse: true },
  elev: { unit: 'm', inverse: false },
  cadence: { unit: 'spm', inverse: false },
};

export function streamLabel(kind: StreamKind): string {
  if (kind === 'hr') return translate('streamChart.heartRate');
  if (kind === 'pace') return translate('streamChart.pace');
  if (kind === 'elev') return translate('streamChart.elevation');
  return translate('streamChart.cadence');
}

/** 序列语义色：心率=青、配速=蓝（与分析页一致）；海拔=中性；步频=琥珀。 */
function streamColor(kind: StreamKind, palette: ChartPalette): string {
  if (kind === 'hr') return palette.hr;
  if (kind === 'pace') return palette.pace;
  if (kind === 'elev') return palette.muted;
  return palette.load;
}

export function streamHasValues(points: TrackPoint[]): boolean {
  return points.some((point) => typeof point.v === 'number');
}

function axisValue(kind: StreamKind, value: number): string {
  if (kind === 'pace') {
    return `${formatDuration(value)}/km`;
  }
  if (kind === 'hr') return `${formatHeartRate(value)} bpm`;
  if (kind === 'elev') return `${formatDecimal(value, 0)} m`;
  return `${formatCadence(value)} spm`;
}

export function buildStreamChartOption(
  kind: StreamKind,
  points: TrackPoint[],
  palette: ChartPalette = CHART_PALETTES.dark,
): EChartsOption {
  const meta = { label: streamLabel(kind), ...STREAM_UNITS[kind] };
  const labels = points.map((point) => formatDuration(point.t));
  const values = points.map((point) => (typeof point.v === 'number' ? point.v : null));

  return {
    animation: false,
    aria: { enabled: true },
    grid: { left: 52, right: 18, top: 16, bottom: 34, containLabel: false },
    tooltip: {
      trigger: 'axis',
      formatter: (params: unknown) => {
        const item = (Array.isArray(params) ? params[0] : params) as
          | { dataIndex?: number }
          | undefined;
        const index = typeof item?.dataIndex === 'number' ? item.dataIndex : -1;
        const point = points[index];
        if (!point) return EMPTY_VALUE;
        const value = typeof point.v === 'number' ? axisValue(kind, point.v) : translate('stream.noValue');
        return `${labels[index]}<br/>${translate('analysisChart.metricValue', { label: meta.label, value })}`;
      },
    },
    xAxis: {
      type: 'category',
      data: labels,
      boundaryGap: false,
      axisLabel: { hideOverlap: true, fontSize: 10 },
      axisTick: { show: false },
    },
    yAxis: {
      type: 'value',
      name: meta.unit,
      nameTextStyle: { color: palette.inkMuted, fontSize: 11 },
      inverse: meta.inverse,
      scale: true,
      axisLabel: { formatter: (value: number) => axisValue(kind, value), fontSize: 10 },
      splitLine: { show: true, lineStyle: { color: palette.line, type: 'dashed', width: 1 } },
    },
    series: [
      {
        name: meta.label,
        type: 'line',
        data: values,
        connectNulls: false,
        showSymbol: false,
        lineStyle: { color: streamColor(kind, palette), width: 2 },
        itemStyle: { color: streamColor(kind, palette) },
      },
    ],
  };
}

