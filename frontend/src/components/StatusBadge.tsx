import type { ReactNode } from 'react';

export type BadgeVariant = 'success' | 'warning' | 'danger' | 'info' | 'neutral';

export interface StatusBadgeProps {
  variant?: BadgeVariant;
  children: ReactNode;
  /** 是否显示状态点（用于连接状态/同步状态） */
  dot?: boolean;
}

/*
 * 状态徽标：中性描边胶囊 + 语义色文字/状态点。
 * 不铺高饱和底色，彩色面积极小；状态始终同时有文字表达。
 */
const VARIANT_CLASS: Record<BadgeVariant, string> = {
  success: 'border-success/25 bg-success-soft text-success',
  warning: 'border-warning/30 bg-warning-soft text-warning',
  danger: 'border-danger/30 bg-danger-soft text-danger',
  info: 'border-info/25 bg-info-soft text-info',
  neutral: 'border-line-strong bg-transparent text-ink-secondary',
};

const DOT_CLASS: Record<BadgeVariant, string> = {
  success: 'bg-success',
  warning: 'bg-warning',
  danger: 'bg-danger',
  info: 'bg-info',
  neutral: 'bg-neutral',
};

/** 状态徽标：同义同色，颜色只表意 */
export default function StatusBadge({ variant = 'neutral', children, dot = false }: StatusBadgeProps) {
  return (
    <span
      className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-full border px-2 py-[3px] text-[11px] font-medium leading-none ${VARIANT_CLASS[variant]}`}
    >
      {dot ? <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${DOT_CLASS[variant]}`} aria-hidden="true" /> : null}
      {children}
    </span>
  );
}
