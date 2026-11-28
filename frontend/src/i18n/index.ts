/**
 * RunnerData i18n：统一 t(key, params) 访问。
 * 组件内禁止写 `zh ? '中文' : 'English'`；所有可见文本经由本模块。
 * 不翻译的内容：活动标题与备注、模型名/ID、数据源名称、用户输入、后端原始错误消息。
 */
import { useCallback, useSyncExternalStore } from 'react';
import zhCN from './locales/zh-CN';
import enUS from './locales/en-US';
import type { MessageKey, MessageParams, Messages } from './types';
import {
  DEFAULT_LOCALE,
  getLocale,
  registerDocumentSync,
  setLocale,
  subscribeLocale,
  type Locale,
} from './store';

export type { Locale } from './store';
export type { MessageKey, MessageParams } from './types';
export { LOCALES, DEFAULT_LOCALE, LOCALE_STORAGE_KEY, getLocale, setLocale, resetLocaleForTests } from './store';

const RESOURCES: Record<Locale, Messages> = {
  'zh-CN': zhCN,
  'en-US': enUS,
};

function lookup(messages: Messages, key: string): string | undefined {
  let node: unknown = messages;
  for (const part of key.split('.')) {
    if (node && typeof node === 'object' && part in (node as Record<string, unknown>)) {
      node = (node as Record<string, unknown>)[part];
    } else {
      return undefined;
    }
  }
  return typeof node === 'string' ? node : undefined;
}

function interpolate(template: string, params?: MessageParams): string {
  if (!params) return template;
  return template.replace(/\{(\w+)\}/g, (match, name: string) => {
    const value = params[name];
    return value === null || value === undefined ? match : String(value);
  });
}

/** 非 Hook 版本：供 lib / charts 等纯函数使用（读取当前语言）。 */
export function translate(key: MessageKey, params?: MessageParams, locale: Locale = getLocale()): string {
  const template = lookup(RESOURCES[locale], key) ?? lookup(RESOURCES[DEFAULT_LOCALE], key) ?? key;
  return interpolate(template, params);
}

export type TFunction = (key: MessageKey, params?: MessageParams) => string;

export interface I18nApi {
  locale: Locale;
  t: TFunction;
  setLocale: (locale: Locale) => void;
}

/** 组件 Hook：订阅语言变化，切换即时生效，不重挂载、不重复请求。 */
export function useI18n(): I18nApi {
  const locale = useSyncExternalStore(subscribeLocale, getLocale, getLocale);
  const t = useCallback<TFunction>((key, params) => translate(key, params, locale), [locale]);
  return { locale, t, setLocale };
}

/** 文档语言与标题同步；在 main.tsx 中调用一次。 */
export function installDocumentLocaleSync(): void {
  registerDocumentSync((locale) => {
    if (typeof document === 'undefined') return;
    document.documentElement.lang = locale;
    document.title = translate('app.documentTitle', undefined, locale);
    const description = document.querySelector('meta[name="description"]');
    if (description) description.setAttribute('content', translate('app.documentDescription', undefined, locale));
  });
}
