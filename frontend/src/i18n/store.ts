/**
 * 语言状态：模块级外部存储（useSyncExternalStore）。
 * - 不依赖 Provider：任何组件（包括测试中单独渲染的组件）都能取到当前语言；
 * - 默认 zh-CN；localStorage `runnerdata.locale` 为持久来源；
 * - 切换时同步 <html lang> 与 document.title，不触发任何 API 请求。
 */
export const LOCALES = ['zh-CN', 'en-US'] as const;
export type Locale = (typeof LOCALES)[number];
export const DEFAULT_LOCALE: Locale = 'zh-CN';
export const LOCALE_STORAGE_KEY = 'runnerdata.locale';

export function isLocale(value: unknown): value is Locale {
  return typeof value === 'string' && (LOCALES as readonly string[]).includes(value);
}

function readStoredLocale(): Locale {
  try {
    const stored = window.localStorage.getItem(LOCALE_STORAGE_KEY);
    return isLocale(stored) ? stored : DEFAULT_LOCALE;
  } catch {
    return DEFAULT_LOCALE;
  }
}

let current: Locale = typeof window === 'undefined' ? DEFAULT_LOCALE : readStoredLocale();
const listeners = new Set<() => void>();

export function getLocale(): Locale {
  return current;
}

export function subscribeLocale(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** 文档级副作用：html lang；document.title 由 i18n/index.ts 注册的回调更新。 */
let documentSync: ((locale: Locale) => void) | null = null;

export function registerDocumentSync(sync: (locale: Locale) => void): void {
  documentSync = sync;
  sync(current);
}

export function setLocale(next: Locale): void {
  if (!isLocale(next)) return;
  try {
    window.localStorage.setItem(LOCALE_STORAGE_KEY, next);
  } catch {
    // 本地存储不可用：本次会话内仍然生效。
  }
  if (next === current) return;
  current = next;
  documentSync?.(next);
  listeners.forEach((listener) => listener());
}

/** 测试专用：恢复默认语言并清空持久化。 */
export function resetLocaleForTests(): void {
  try {
    window.localStorage.removeItem(LOCALE_STORAGE_KEY);
  } catch {
    // ignore
  }
  current = DEFAULT_LOCALE;
  documentSync?.(current);
  listeners.forEach((listener) => listener());
}
