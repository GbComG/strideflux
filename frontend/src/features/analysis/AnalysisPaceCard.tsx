import type { ApiError } from '../../api/client';
import type { AnalysisPace } from '../../api/types';
import { formatCount, formatDistanceMeters, formatPace } from '../../lib/format';
import Card from '../../components/Card';
import EmptyState from '../../components/EmptyState';
import Skeleton from '../../components/Skeleton';
import AnalysisErrorMessage from './AnalysisErrorMessage';
import { bucketText } from './bucketText';
import { useI18n } from '../../i18n';

export interface AnalysisPaceCardProps {
  data: AnalysisPace | null;
  loading: boolean;
  error: ApiError | null;
  onRetry: () => void;
}

/**
 * 配速明细（GET /analysis/pace）：逐桶加权配速，条形宽度与配速成反比（越快越长）。
 * 数值全部来自后端；无有效配速的桶显示“—”，不猜测、不插值。
 */
export default function AnalysisPaceCard({ data, loading, error, onRetry }: AnalysisPaceCardProps) {
  const { t } = useI18n();
  if (loading) return <Card title={t('analysisPaceCard.paceBreakdown')}><Skeleton lines={5} /></Card>;
  if (error) return <AnalysisErrorMessage error={error} onRetry={onRetry} title={t('analysisPaceCard.failedLoadPaceBreakdown')} />;
  if (!data || data.points.length === 0) {
    return (
      <Card title={t('analysisPaceCard.paceBreakdown')}>
        <EmptyState title={t('analysisPaceCard.noPaceDataPeriod')} description={t('analysisPaceCard.weightedPaceOnlyCalculated')} />
      </Card>
    );
  }

  const paces = data.points
    .map((point) => point.avg_pace_s_per_km)
    .filter((value): value is number => typeof value === 'number' && value > 0);
  const fastest = paces.length ? Math.min(...paces) : null;

  return (
    <Card
      title={t('analysisPaceCard.paceBreakdown')}
      description={t('analysisPaceCard.weightedPacePerPeriod')}
    >
      <div className="space-y-2">
        {data.points.map((point) => {
          const pace = point.avg_pace_s_per_km;
          const width = fastest && pace ? Math.max(12, Math.round((fastest / pace) * 100)) : 0;
          return (
            <div key={point.bucket}>
              <div className="flex items-baseline justify-between gap-2">
                <span className="text-caption text-ink-secondary">{bucketText(point.bucket)}</span>
                <span className="text-body font-semibold text-ink">{formatPace(pace)}</span>
              </div>
              <div className="mt-1 h-1.5 w-full rounded bg-neutral-soft">
                {width ? (
                  <div className="h-1.5 rounded bg-accent/80" style={{ width: `${width}%` }} />
                ) : null}
              </div>
              <p className="mt-0.5 text-[11px] text-ink-muted">
                {t('analysisPaceCard.activities', { v1: formatCount(point.activity_count), v2: formatDistanceMeters(point.total_distance_m) })}
              </p>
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
