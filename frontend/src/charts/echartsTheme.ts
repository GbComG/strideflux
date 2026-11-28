/**
 * ECharts 双主题注册：runnerdata-dark / runnerdata-light。
 * 配色、网格、字体、提示框集中在此，数值来自 theme/palette.ts；
 * 图表组件不得各自定义颜色，避免出现“同义不同色”。
 */
import * as echarts from 'echarts';
import { CHART_PALETTES, type ChartPalette } from '../theme/palette';
import type { ThemeName } from '../theme/store';

export const ECHARTS_THEME_NAMES: Record<ThemeName, string> = {
  dark: 'runnerdata-dark',
  light: 'runnerdata-light',
};

/** 兼容旧引用：默认（深色）主题名 */
export const ECHARTS_THEME_NAME = ECHARTS_THEME_NAMES.dark;

/** 兼容旧引用：深色主题序列色板（主序列 / 配速 / 心率 / 负荷 / 中性） */
export const CHART_PALETTE = [
  CHART_PALETTES.dark.volume,
  CHART_PALETTES.dark.pace,
  CHART_PALETTES.dark.hr,
  CHART_PALETTES.dark.load,
  CHART_PALETTES.dark.neutral,
] as const;

const FONT_FAMILY =
  'Inter, "SF Pro Text", -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei UI", system-ui, sans-serif';

function buildTheme(p: ChartPalette) {
  return {
    color: [p.volume, p.pace, p.hr, p.load, p.neutral],
    backgroundColor: 'transparent',
    textStyle: { fontFamily: FONT_FAMILY, color: p.inkSecondary, fontSize: 12 },
    title: {
      textStyle: { color: p.ink, fontSize: 14, fontWeight: 600 },
      subtextStyle: { color: p.inkMuted, fontSize: 12 },
    },
    legend: {
      textStyle: { color: p.inkSecondary, fontSize: 12 },
      itemWidth: 10,
      itemHeight: 10,
      icon: 'roundRect',
    },
    tooltip: {
      backgroundColor: p.surfaceRaised,
      borderColor: p.lineStrong,
      borderWidth: 1,
      textStyle: { color: p.ink, fontSize: 12, fontFamily: FONT_FAMILY },
      extraCssText: `border-radius: 10px; box-shadow: ${p.tooltipShadow};`,
    },
    categoryAxis: {
      axisLine: { lineStyle: { color: p.lineStrong } },
      axisTick: { show: false },
      axisLabel: { color: p.inkMuted, fontSize: 11 },
      splitLine: { show: false },
    },
    valueAxis: {
      axisLine: { show: false },
      axisTick: { show: false },
      axisLabel: { color: p.inkMuted, fontSize: 11 },
      nameTextStyle: { color: p.inkMuted, fontSize: 11 },
      splitLine: { show: true, lineStyle: { color: p.line, type: 'dashed' as const, width: 1 } },
    },
    timeAxis: {
      axisLine: { lineStyle: { color: p.lineStrong } },
      axisLabel: { color: p.inkMuted, fontSize: 11 },
      splitLine: { show: false },
    },
    line: { smooth: false, symbol: 'circle', symbolSize: 5, lineStyle: { width: 2 } },
    bar: { barMaxWidth: 36, itemStyle: { borderRadius: [3, 3, 0, 0] } },
    scatter: { symbolSize: 7, itemStyle: { opacity: 0.8 } },
    pie: { itemStyle: { borderColor: p.surface, borderWidth: 2 } },
  };
}

const registered = new Set<ThemeName>();

/** 幂等注册指定主题；返回主题名供 echarts.init 使用 */
export function registerEchartsTheme(theme: ThemeName = 'dark'): string {
  const name = ECHARTS_THEME_NAMES[theme];
  if (!registered.has(theme)) {
    echarts.registerTheme(name, buildTheme(CHART_PALETTES[theme]));
    registered.add(theme);
  }
  return name;
}
