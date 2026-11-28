import { createContext, useCallback, useContext, useMemo, useState } from 'react';
import type { ReactNode } from 'react';
import { useI18n, type MessageKey, type MessageParams } from '../i18n';

export type ToastVariant = 'info' | 'success' | 'warning' | 'danger';

/**
 * 提示状态只保存稳定翻译 key、插值参数与类型。
 * 不保存已经翻译完成的字符串，因此语言切换后已有提示会立即按新语言重绘。
 */
export interface ToastItem {
  id: number;
  messageKey: MessageKey;
  params?: MessageParams;
  variant: ToastVariant;
}

export interface ToastApi {
  items: ToastItem[];
  /** 推送一条提示；自动 4s 消失 */
  push: (messageKey: MessageKey, variant?: ToastVariant, params?: MessageParams) => void;
  dismiss: (id: number) => void;
}

const ToastContext = createContext<ToastApi | null>(null);

/* 中性浮层 + 左侧语义色细条；状态由图标形状与色条共同表达 */
const BAR_CLASS: Record<ToastVariant, string> = {
  info: 'bg-ink-muted',
  success: 'bg-success',
  warning: 'bg-warning',
  danger: 'bg-danger',
};

let toastSeed = 0;

function ToastViewport({ items, dismiss }: { items: ToastItem[]; dismiss: (id: number) => void }) {
  const { t } = useI18n();
  return (
    <div className="pointer-events-none fixed bottom-6 right-6 z-50 flex w-[calc(100%-3rem)] max-w-sm flex-col gap-2">
      {items.map((item) => (
        <div
          key={item.id}
          className="rd-enter pointer-events-auto relative overflow-hidden rounded-panel border border-line-strong bg-surface-raised py-3 pl-4 pr-3 text-caption shadow-overlay"
          role={item.variant === 'danger' ? 'alert' : 'status'}
          data-variant={item.variant}
          data-testid="toast"
        >
          <span className={`absolute inset-y-0 left-0 w-[3px] ${BAR_CLASS[item.variant]}`} aria-hidden="true" />
          <div className="flex items-start justify-between gap-3">
            <span className="text-ink">{t(item.messageKey, item.params)}</span>
            <button
              type="button"
              onClick={() => dismiss(item.id)}
              className="-mr-1 -mt-0.5 rounded px-1 text-ink-muted transition-colors hover:text-ink"
              aria-label={t('common.toastClose')}
            >
              ×
            </button>
          </div>
        </div>
      ))}
    </div>
  );
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([]);

  const dismiss = useCallback((id: number) => {
    setItems((current) => current.filter((item) => item.id !== id));
  }, []);

  const push = useCallback(
    (messageKey: MessageKey, variant: ToastVariant = 'info', params?: MessageParams) => {
      toastSeed += 1;
      const id = toastSeed;
      setItems((current) => [...current, { id, messageKey, params, variant }]);
      window.setTimeout(() => dismiss(id), 4_000);
    },
    [dismiss],
  );

  const value = useMemo<ToastApi>(() => ({ items, push, dismiss }), [items, push, dismiss]);

  return (
    <ToastContext.Provider value={value}>
      {children}
      <ToastViewport items={items} dismiss={dismiss} />
    </ToastContext.Provider>
  );
}

export function useToast(): ToastApi {
  const context = useContext(ToastContext);
  if (!context) throw new Error('useToast must be used inside <ToastProvider>');
  return context;
}
