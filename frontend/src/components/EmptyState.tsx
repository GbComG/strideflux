import type { ReactNode } from 'react';

export interface EmptyStateProps {
  title: string;
  /** 明确说明"为什么是空的"，禁止用假数据填充 */
  description?: string;
  /** 下一步落地说明，例如数据来源接口 */
  hint?: string;
  action?: ReactNode;
  /** compact 用于卡片内部 */
  compact?: boolean;
}

/** 空态：所有"还没有数据"的地方统一用它，并说明原因与数据来源 */
export default function EmptyState({
  title,
  description,
  hint,
  action,
  compact = false,
}: EmptyStateProps) {
  return (
    <div
      className={`flex flex-col items-center justify-center rounded-panel border border-dashed border-line-strong/70 text-center ${
        compact ? 'px-4 py-7' : 'px-6 py-14'
      }`}
    >
      <svg width="28" height="28" viewBox="0 0 28 28" fill="none" aria-hidden="true" className="text-ink-muted">
        <path d="M4 20.5h20" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
        <path d="M4 14h4M11 14h2M16 14h8" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeDasharray="0.1 0" />
        <path d="M4 7.5h20" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" opacity=".45" />
      </svg>
      <h3 className="mt-3 text-body font-medium text-ink">{title}</h3>
      {description ? (
        <p className="mt-1 max-w-md text-caption text-ink-secondary">{description}</p>
      ) : null}
      {hint ? (
        <p className="mt-2.5 max-w-md">
          <span className="rounded-badge bg-surface-raised px-1.5 py-0.5 font-mono text-[11px] text-ink-secondary">
            {hint}
          </span>
        </p>
      ) : null}
      {action ? <div className="mt-4">{action}</div> : null}
    </div>
  );
}
