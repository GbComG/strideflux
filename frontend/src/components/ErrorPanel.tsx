import type { ReactNode } from 'react';
import { useI18n } from '../i18n';
import { isKnownClientError, localizedErrorMessage, type ErrorLike } from '../lib/errorText';

export interface ErrorPanelProps {
  /** 主标题，例如“最近活动读取失败” */
  title: string;
  error: ErrorLike;
  onRetry?: () => void;
  retryLabel?: string;
  /** 是否显示 request_id（诊断） */
  showRequestId?: boolean;
  children?: ReactNode;
  /** compact：卡片内的单行变体 */
  compact?: boolean;
}

/**
 * 统一失败态：标题 + `code · message` + 可选 request_id + 重试。
 * 只用状态色描边与浅底表达失败，配合文字与图标，不只靠颜色。
 */
export default function ErrorPanel({
  title,
  error,
  onRetry,
  retryLabel,
  showRequestId = true,
  children,
  compact = false,
}: ErrorPanelProps) {
  const { t } = useI18n();
  const message = localizedErrorMessage(error);
  const diagnostic = isKnownClientError(error) ? error.message : null;
  return (
    <div
      className={`rounded-panel border border-danger/30 bg-danger-soft ${compact ? 'px-3 py-2.5' : 'p-4'}`}
      role="alert"
    >
      <div className="flex items-start gap-2.5">
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true" className="mt-0.5 shrink-0 text-danger">
          <circle cx="12" cy="12" r="9" stroke="currentColor" strokeWidth="1.8" />
          <path d="M12 7.5v5.5M12 16.4v.1" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
        </svg>
        <div className="min-w-0 flex-1">
          <p className="text-body font-medium text-danger">{title}</p>
          <p className="mt-1 break-words text-caption text-ink-secondary">
            {t('common.errorLine', { code: error.code, message })}
          </p>
          {diagnostic ? <p className="mt-1 break-all font-mono text-[11px] text-ink-muted">{diagnostic}</p> : null}
          {showRequestId && error.request_id ? (
            <p className="mt-1 font-mono text-[11px] text-ink-muted">{t('common.requestId', { id: error.request_id })}</p>
          ) : null}
          {children}
          {onRetry ? (
            <button type="button" onClick={onRetry} className="rd-btn rd-btn-secondary mt-3">
              {retryLabel ?? t('common.retry')}
            </button>
          ) : null}
        </div>
      </div>
    </div>
  );
}
