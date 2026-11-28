import { useI18n } from '../i18n';

export type StatValue = string | number | null | undefined;

export interface StatCardProps {
  label: string;
  /**
   * 指标值：只允许传入后端返回的原始值。
   * null/undefined 会在 UI 渲染为 "—"（无数据），绝不填充 0 或示例值。
   */
  value: StatValue;
  unit?: string;
  hint?: string;
  /** placeholder：尚未接入的指标，显式标注“待接入” */
  status?: 'live' | 'placeholder';
  /**
   * card：独立卡片（默认）；
   * inline：嵌入大面板的指标栏，无边框，靠细分隔线成组。
   */
  variant?: 'card' | 'inline';
  /** 当前值强调（只用于“当前/主”指标） */
  emphasis?: boolean;
}

/** 指标块：数字是主角，单位弱一档；数值来自后端，未接入时显式标注占位 */
export default function StatCard({
  label,
  value,
  unit,
  hint,
  status = 'live',
  variant = 'card',
  emphasis = false,
}: StatCardProps) {
  const { t } = useI18n();
  const isEmpty = value === null || value === undefined;
  const display = isEmpty ? '—' : String(value);
  const shell = variant === 'card' ? 'rd-card min-h-[112px] p-4' : 'py-1';

  return (
    <div className={shell}>
      <div className="flex items-center justify-between gap-2">
        <span className="rd-eyebrow">{label}</span>
        {status === 'placeholder' ? (
          <span className="rounded-badge bg-neutral-soft px-1.5 py-0.5 text-[11px] text-ink-muted">
            {t('common.pending')}
          </span>
        ) : null}
      </div>
      <div className="mt-2.5 flex items-baseline gap-1.5">
        <span
          className={`rd-figure text-metric ${isEmpty ? 'text-ink-muted' : emphasis ? 'text-accent' : 'text-ink'}`}
          aria-label={unit ? `${label} ${display} ${unit}` : `${label} ${display}`}
        >
          {display}
        </span>
        {unit ? <span className="text-caption font-medium text-ink-muted">{unit}</span> : null}
      </div>
      {hint ? <p className="mt-1.5 text-[12px] leading-snug text-ink-muted">{hint}</p> : null}
    </div>
  );
}
