/**
 * ECharts 统一封装：双主题、加载态、空态、随容器尺寸自适应。
 * 约定：option 中的数据必须直接来自后端返回的结构化序列；
 * 前端只做比例映射与格式化，不做统计计算。
 *
 * 主题切换：实例以当前主题名 init；主题变化时 dispose 并按新主题重建，
 * 不重新请求数据、不丢失 option。
 */
import { useEffect, useRef } from 'react';
import * as echarts from 'echarts';
import type { EChartsOption } from 'echarts';
import { registerEchartsTheme } from './echartsTheme';
import EmptyState from '../components/EmptyState';
import Skeleton from '../components/Skeleton';
import { useTheme } from '../theme/store';
import { useI18n } from '../i18n';

export interface EChartProps {
  /** 建议由调用方 useMemo 稳定引用，避免重复 setOption */
  option: EChartsOption;
  height?: number | string;
  loading?: boolean;
  /** 无数据时必须为 true：展示空态，而不是渲染空坐标系 */
  empty?: boolean;
  emptyTitle?: string;
  emptyHint?: string;
  className?: string;
  /** 可访问名称；调用方提供时替代通用“数据图表”。 */
  ariaLabel?: string;
}

export default function EChart({
  option,
  height = 320,
  loading = false,
  empty = false,
  emptyTitle,
  emptyHint,
  className = '',
  ariaLabel,
}: EChartProps) {
  const { t } = useI18n();
  const { theme } = useTheme();
  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<ReturnType<typeof echarts.init> | null>(null);

  useEffect(() => {
    const element = containerRef.current;
    if (!element || loading || empty) return;

    const themeName = registerEchartsTheme(theme);
    const chart = echarts.init(element, themeName, { renderer: 'canvas' });
    chartRef.current = chart;
    chart.setOption(option, true);

    const observer = new ResizeObserver(() => chart.resize());
    observer.observe(element);
    const handleWindowResize = () => chart.resize();
    window.addEventListener('resize', handleWindowResize);

    return () => {
      observer.disconnect();
      window.removeEventListener('resize', handleWindowResize);
      chart.dispose();
      chartRef.current = null;
    };
  }, [option, loading, empty, theme]);

  if (loading) {
    return (
      <div className={className} style={{ height }}>
        <Skeleton lines={5} />
      </div>
    );
  }

  if (empty) {
    return (
      <div className={className} style={{ height }}>
        <EmptyState title={emptyTitle ?? t('common.chart.emptyTitle')} hint={emptyHint} compact />
      </div>
    );
  }

  return (
    <div
      ref={containerRef}
      className={className}
      style={{ height }}
      aria-label={ariaLabel ?? t('common.chart.ariaDefault')}
      role="img"
      data-chart-theme={theme}
    />
  );
}
