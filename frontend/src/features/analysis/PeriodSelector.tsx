import type { AnalysisRangeKey } from '../../lib/analysis';
import { ANALYSIS_RANGES } from '../../lib/analysis';
import { useI18n } from '../../i18n';

export interface PeriodSelectorProps {
  value: AnalysisRangeKey;
  onChange: (value: AnalysisRangeKey) => void;
  disabled?: boolean;
}

/** 分析页周期选择：提供 B1 已支持的周期 + 滚动 12 个月（复用 volume 的 custom 区间）。 */
export default function PeriodSelector({ value, onChange, disabled = false }: PeriodSelectorProps) {
  const { t } = useI18n();
  return (
    <div
      className="inline-flex flex-wrap items-center gap-1 rounded-control border border-line bg-surface-sunken p-1"
      role="group"
      aria-label={t('periodSelector.period')}
    >
      {ANALYSIS_RANGES.map((option) => {
        const selected = option.key === value;
        return (
          <button
            key={option.key}
            type="button"
            disabled={disabled}
            aria-pressed={selected}
            data-testid={`period-${option.key}`}
            onClick={() => onChange(option.key)}
            className={`rounded-[6px] px-3 py-1.5 text-caption transition-colors duration-200 motion-reduce:transition-none ${
              selected
                ? 'bg-surface-raised text-ink ring-1 ring-accent/50'
                : 'text-ink-secondary hover:bg-surface-raised hover:text-ink'
            } disabled:cursor-not-allowed disabled:opacity-50`}
          >
            {option.label}
          </button>
        );
      })}
    </div>
  );
}
