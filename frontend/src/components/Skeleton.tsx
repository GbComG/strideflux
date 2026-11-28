import { useI18n } from '../i18n';

export interface SkeletonProps {
  /** 行数；用于文本块占位 */
  lines?: number;
  className?: string;
  /** 可覆盖“加载中”的可访问名称，保留单一 status 节点 */
  ariaLabel?: string;
}

/** 加载态骨架：只表达"正在取数"，不表达任何数值 */
export default function Skeleton({ lines = 1, className = '', ariaLabel }: SkeletonProps) {
  const { t } = useI18n();
  return (
    <div className={`w-full ${className}`} role="status" aria-label={ariaLabel ?? t('common.loading')}>
      {Array.from({ length: Math.max(1, lines) }).map((_, index) => (
        <div
          key={index}
          className="mb-2.5 h-3 animate-pulse rounded-full bg-neutral-soft last:mb-0"
          style={{ animationDuration: '1.4s', width: index === lines - 1 && lines > 1 ? '62%' : undefined }}
        />
      ))}
    </div>
  );
}
