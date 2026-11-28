import type { ReactNode } from 'react';

export interface CardProps {
  title?: string;
  description?: string;
  /** 标题上方的小号眉题（分区语义，例如“训练负荷”） */
  eyebrow?: string;
  /** 右上角操作区 */
  actions?: ReactNode;
  children?: ReactNode;
  className?: string;
  /** 内容内边距：密集列表用 sm */
  padding?: 'none' | 'sm' | 'md' | 'lg';
  /** plain：无边框、无底色，仅用于已在面板内部的分组 */
  tone?: 'default' | 'plain';
}

const PADDING_CLASS: Record<NonNullable<CardProps['padding']>, string> = {
  none: '',
  sm: 'p-4',
  md: 'p-5',
  lg: 'p-6 md:p-7',
};

/**
 * 统一面板：深色为哑光石墨面 + 1px 边界；浅色为白面 + 0.5px 级细阴影。
 * 标题区不再用整条分隔线切开，靠字号与间距建立层级。
 */
export default function Card({
  title,
  description,
  eyebrow,
  actions,
  children,
  className = '',
  padding = 'md',
  tone = 'default',
}: CardProps) {
  const hasHeader = Boolean(title || description || actions || eyebrow);
  const shell = tone === 'plain' ? '' : 'rd-card';

  return (
    <section className={`${shell} min-w-0 ${className}`}>
      {hasHeader ? (
        <header className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2 px-5 pt-5">
          <div className="min-w-0 flex-1">
            {eyebrow ? <p className="rd-eyebrow mb-1.5">{eyebrow}</p> : null}
            {title ? <h2 className="text-subtitle font-semibold text-ink">{title}</h2> : null}
            {description ? (
              <p className="mt-1 max-w-3xl text-caption text-ink-secondary">{description}</p>
            ) : null}
          </div>
          {actions ? <div className="flex shrink-0 flex-wrap items-center gap-2">{actions}</div> : null}
        </header>
      ) : null}
      <div className={`${PADDING_CLASS[padding]} ${hasHeader && padding !== 'none' ? 'pt-4' : ''} ${hasHeader && padding === 'none' ? 'mt-4' : ''}`}>
        {children}
      </div>
    </section>
  );
}
