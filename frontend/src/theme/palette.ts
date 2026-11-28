/**
 * 图表与地图的主题色板（与 styles/index.css 中的语义令牌数值一致）。
 * 图表组件不得各自写色值：一律通过 getChartPalette(theme) 解析。
 *
 * 序列语义固定（跨页面同色）：
 *   volume  跑量/距离（品牌橙）   pace 配速（蓝）
 *   hr      心率（青）            load 负荷/能力/成绩（琥珀）
 *   neutral 背景序列/对照（中性灰）
 */
import type { ThemeName } from './store';

export interface ChartPalette {
  volume: string;
  pace: string;
  hr: string;
  load: string;
  neutral: string;
  /** 次级对照序列（例如上一周期），始终为中性色 */
  muted: string;
  accent: string;
  success: string;
  warning: string;
  danger: string;
  info: string;
  ink: string;
  inkSecondary: string;
  inkMuted: string;
  line: string;
  lineStrong: string;
  surface: string;
  surfaceRaised: string;
  surfaceSunken: string;
  /** 心率五区：同一色相从浅到深，避免彩虹色 */
  hrZones: [string, string, string, string, string];
  /** 日历热力：中性底 + 品牌色四档 */
  heat: [string, string, string, string, string];
  tooltipShadow: string;
}

const DARK: ChartPalette = {
  volume: '#ff6b2c',
  pace: '#5b8cff',
  hr: '#2cc9b5',
  load: '#f2b340',
  neutral: '#39414b',
  muted: '#5c6672',
  accent: '#ff6b2c',
  success: '#3ccf91',
  warning: '#f2b340',
  danger: '#f26d6d',
  info: '#5ea8ff',
  ink: '#eceff2',
  inkSecondary: '#a4adb8',
  inkMuted: '#7f8995',
  line: '#20252c',
  lineStrong: '#2b323b',
  surface: '#121519',
  surfaceRaised: '#181c21',
  surfaceSunken: '#0e1013',
  hrZones: ['#1d4f4a', '#22766d', '#2a9f92', '#2cc9b5', '#8fe6da'],
  heat: ['#181c21', '#4a2a1c', '#8a3f1f', '#cf5523', '#ff7a40'],
  tooltipShadow: '0 18px 48px rgba(0,0,0,.55)',
};

const LIGHT: ChartPalette = {
  volume: '#e5561a',
  pace: '#2f6be0',
  hr: '#0f9e8c',
  load: '#c98a14',
  neutral: '#c7c7cc',
  muted: '#aeaeb2',
  accent: '#c9450e',
  success: '#177a4c',
  warning: '#a8650f',
  danger: '#c93030',
  info: '#1d63d6',
  ink: '#1d1d1f',
  inkSecondary: '#48484d',
  inkMuted: '#6e6e73',
  line: '#e5e5ea',
  lineStrong: '#d1d1d6',
  surface: '#ffffff',
  surfaceRaised: '#ffffff',
  surfaceSunken: '#f5f5f7',
  hrZones: ['#cdeee9', '#8fd8cd', '#4fbfaf', '#0f9e8c', '#0a6c60'],
  heat: ['#f0f0f3', '#fbd9c8', '#f5a47e', '#ea7440', '#c9450e'],
  tooltipShadow: '0 12px 32px rgba(0,0,0,.12)',
};

export const CHART_PALETTES: Record<ThemeName, ChartPalette> = { dark: DARK, light: LIGHT };

export function getChartPalette(theme: ThemeName): ChartPalette {
  return CHART_PALETTES[theme];
}
