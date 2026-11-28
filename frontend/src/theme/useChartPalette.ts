import { getChartPalette, type ChartPalette } from './palette';
import { useTheme } from './store';

/** 组件内取当前主题色板；作为 useMemo 依赖，主题切换时重建 option。 */
export function useChartPalette(): ChartPalette {
  const { theme } = useTheme();
  return getChartPalette(theme);
}
