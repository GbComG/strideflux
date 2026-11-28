import { ANALYSIS_METRICS, type AnalysisMetricKey } from '../../lib/analysis';
import { useI18n } from '../../i18n';

export interface MetricSelectorProps {
  value: AnalysisMetricKey;
  onChange: (value: AnalysisMetricKey) => void;
  availability: Record<AnalysisMetricKey, boolean>;
  disabled?: boolean;
}

/** 指标单选分段控件；后端没有分桶字段时明确标记不可用，而不是画假数据。 */
export default function MetricSelector({
  value,
  onChange,
  availability,
  disabled = false,
}: MetricSelectorProps) {
  const { t } = useI18n();
  return (
    <div
      className="flex flex-wrap items-center gap-1 rounded-control border border-line bg-surface-sunken p-1"
      role="radiogroup"
      aria-label={t('metricSelector.analysisMetric')}
    >
      {ANALYSIS_METRICS.map((metric) => {
        const selected = metric.key === value;
        const available = availability[metric.key];
        return (
          <button
            key={metric.key}
            type="button"
            role="radio"
            aria-checked={selected}
            disabled={disabled || !available}
            title={available ? undefined : t('metricSelector.backendReturnedNoUsable')}
            data-testid={`metric-${metric.key}`}
            onClick={() => onChange(metric.key)}
            className={`rounded-[6px] px-3 py-1.5 text-caption transition-colors duration-200 motion-reduce:transition-none ${
              selected
                ? 'bg-surface-raised text-ink ring-1 ring-accent/50'
                : 'text-ink-secondary hover:bg-surface-raised hover:text-ink'
            } disabled:cursor-not-allowed disabled:text-ink-muted/60 disabled:opacity-60`}
          >
            {metric.label}
            {available ? null : <span className="ml-1 text-[10px] text-ink-muted">{t('metricSelector.unavailable')}</span>}
          </button>
        );
      })}
    </div>
  );
}
