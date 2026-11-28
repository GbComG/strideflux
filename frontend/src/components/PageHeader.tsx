import type { ReactNode } from 'react';

export interface PageHeaderProps {
  title: string;
  description?: string;
  /** 标题上方眉题（所属模块） */
  eyebrow?: string;
  /** 阶段/状态徽标 */
  badge?: ReactNode;
  /** 主操作区 */
  actions?: ReactNode;
}

/**
 * 全局页面头：眉题 + 大标题 + 说明 + 操作。
 * 标题使用显示字族与紧凑字距，是每页唯一的“大字”文本（数字指标除外）。
 */
export default function PageHeader({ title, description, eyebrow, badge, actions }: PageHeaderProps) {
  return (
    <div className="mb-8 flex flex-wrap items-end justify-between gap-x-6 gap-y-4">
      <div className="min-w-0">
        {eyebrow ? <p className="rd-eyebrow mb-2">{eyebrow}</p> : null}
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="font-[family-name:var(--font-display)] text-page font-semibold tracking-[-0.025em] text-ink">
            {title}
          </h1>
          {badge}
        </div>
        {description ? (
          <p className="mt-2 max-w-2xl text-body text-ink-secondary">{description}</p>
        ) : null}
      </div>
      {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
    </div>
  );
}
