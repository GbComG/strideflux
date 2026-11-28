import type { ApiError } from '../../api/client';
import type { AnalysisHr } from '../../api/types';
import { formatCount, formatHeartRate, formatPercent } from '../../lib/format';
import Card from '../../components/Card';
import EmptyState from '../../components/EmptyState';
import Skeleton from '../../components/Skeleton';
import AnalysisErrorMessage from './AnalysisErrorMessage';
import { bucketText } from './bucketText';
import { useI18n } from '../../i18n';

export interface AnalysisHrCardProps {
  data: AnalysisHr | null;
  loading: boolean;
  error: ApiError | null;
  onRetry: () => void;
}

/**
 * 心率明细（GET /analysis/hr）：逐桶活动级摘要心率 + 覆盖率。
 * 覆盖率 < 100% 时明确标注，避免把“部分活动缺心率”当成全部样本。
 */
export default function AnalysisHrCard({ data, loading, error, onRetry }: AnalysisHrCardProps) {
  const { t } = useI18n();
  if (loading) return <Card title={t('analysisHrCard.heartRateBreakdown')}><Skeleton lines={5} /></Card>;
  if (error) return <AnalysisErrorMessage error={error} onRetry={onRetry} title={t('analysisHrCard.failedLoadHeartRate')} />;
  if (!data || data.points.length === 0) {
    return (
      <Card title={t('analysisHrCard.heartRateBreakdown')}>
        <EmptyState title={t('analysisHrCard.noHeartRateData')} description={t('analysisHrCard.activitiesNeedAverageHeart')} />
      </Card>
    );
  }

  const values = data.points
    .map((point) => point.avg_hr_exact ?? point.avg_hr)
    .filter((value): value is number => typeof value === 'number');
  const min = values.length ? Math.min(...values) - 5 : 0;
  const max = values.length ? Math.max(...values) + 5 : 0;
  const span = max - min || 1;

  return (
    <Card title={t('analysisHrCard.heartRateBreakdown')} description={t('analysisHrCard.activityLevelSummaryHeart')}>
      <div className="space-y-2">
        {data.points.map((point) => {
          const exact = point.avg_hr_exact ?? point.avg_hr;
          const width =
            typeof exact === 'number' ? Math.max(8, Math.round(((exact - min) / span) * 100)) : 0;
          const coverage = point.hr_coverage;
          return (
            <div key={point.bucket}>
              <div className="flex items-baseline justify-between gap-2">
                <span className="text-caption text-ink-secondary">{bucketText(point.bucket)}</span>
                <span className="flex items-baseline gap-2">
                  {coverage !== null && coverage < 0.99 ? (
                    <span className="rounded-badge bg-warning-soft px-1.5 py-0.5 text-[11px] text-warning">
                      {t('analysisHrCard.coverage', { v1: formatPercent(coverage) })}
                    </span>
                  ) : null}
                  <span className="text-body font-semibold text-ink">{formatHeartRate(exact)}</span>
                </span>
              </div>
              <div className="mt-1 h-1.5 w-full rounded bg-neutral-soft">
                {width ? (
                  <div className="h-1.5 rounded bg-rose-400/80" style={{ width: `${width}%` }} />
                ) : null}
              </div>
              <p className="mt-0.5 text-[11px] text-ink-muted">{t('analysisHrCard.included', { v1: formatCount(point.activity_count) })}</p>
            </div>
          );
        })}
      </div>
      <p className="mt-3 text-[11px] text-ink-muted">
        {t('analysisPaceCard.samplesDefinition', { sample_size: data.sample_size, metric_definition_ref: data.metric_definition_ref, algorithm_version: data.algorithm_version })}
      </p>
    </Card>
  );
}
