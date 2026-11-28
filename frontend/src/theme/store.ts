/**
 * 主题状态：dark | light。
 * - localStorage `runnerdata.theme` 为即时来源；默认 dark（品牌主视觉）。
 * - 根元素 data-theme + color-scheme + meta[name=color-scheme] 同步；
 * - 首屏由 index.html 内联脚本在绘制前设置，避免深色用户看到白闪；
 * - 切换不触发任何 API 请求，不改变查询参数。
 */
import { useSyncExternalStore } from 'react';

export const THEMES = ['dark', 'light'] as const;
export type ThemeName = (typeof THEMES)[number];
export const DEFAULT_THEME: ThemeName = 'dark';
export const THEME_STORAGE_KEY = 'runnerdata.theme';

export function isThemeName(value: unknown): value is ThemeName {
  return value === 'dark' || value === 'light';
}

function readStoredTheme(): ThemeName {
  try {
    const stored = window.localStorage.getItem(THEME_STORAGE_KEY);
    return isThemeName(stored) ? stored : DEFAULT_THEME;
  } catch {
    return DEFAULT_THEME;
  }
}

let current: ThemeName = typeof window === 'undefined' ? DEFAULT_THEME : readStoredTheme();
const listeners = new Set<() => void>();

export function applyThemeToDocument(theme: ThemeName): void {
  if (typeof document === 'undefined') return;
  const root = document.documentElement;
  root.dataset.theme = theme;
  root.style.colorScheme = theme;
  const meta = document.querySelector('meta[name="color-scheme"]');
  if (meta) meta.setAttribute('content', theme);
}

export function getTheme(): ThemeName {
  return current;
}

export function subscribeTheme(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function setTheme(next: ThemeName): void {
  if (!isThemeName(next)) return;
  try {
    window.localStorage.setItem(THEME_STORAGE_KEY, next);
  } catch {
    // 本地存储不可用：本次会话内仍然生效。
  }
  if (next === current) return;
  current = next;
  applyThemeToDocument(next);
  listeners.forEach((listener) => listener());
}

/** 应用启动时调用：与 index.html 内联脚本结果对齐（幂等）。 */
export function installTheme(): void {
  applyThemeToDocument(current);
}

export function useTheme(): { theme: ThemeName; setTheme: (theme: ThemeName) => void } {
  const theme = useSyncExternalStore(subscribeTheme, getTheme, getTheme);
  return { theme, setTheme };
}

/** 测试专用。 */
export function resetThemeForTests(): void {
  try {
    window.localStorage.removeItem(THEME_STORAGE_KEY);
  } catch {
    // ignore
  }
  current = DEFAULT_THEME;
  applyThemeToDocument(current);
  listeners.forEach((listener) => listener());
}
