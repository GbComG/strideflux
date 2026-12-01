import type { ApiError } from '../../api/client';
import type { AnalysisStructure } from '../../api/types';
import {
  formatActivityType,
  formatCount,
  formatDecimal,
  formatDistanceMeters,
  formatDuration,
  formatPace,
} from '../../lib/format';
import Card from '../../components/Card';
import EmptyState from '../../components/EmptyState';
import Skeleton from '../../components/Skeleton';
import AnalysisErrorMessage from './AnalysisErrorMessage';
import { useI18n } from '../../i18n';

export interface AnalysisStructureCardProps {
  data: AnalysisStructure | null;
  loading: boolean;
  error: ApiError | null;
  onRetry: () => void;
}

/**
 * 训练结构（GET /analysis/structure）：各运动类型的距离/时长占比。
 * 占比由后端计算，前端直接展示，不二次汇总。
 */
export default function AnalysisStructureCard({ data, loading, error, onRetry }: AnalysisStructureCardProps) {
  const { t } = useI18n();
  if (loading) return <Card title={t('analysisStructureCard.trainingStructure')}><Skeleton lines={4} /></Card>;
  if (error) return <AnalysisErrorMessage error={error} onRetry={onRetry} title={t('analysisStructureCard.failedLoadTrainingStructure')} />;
  if (!data || data.items.length === 0) {
    return (
      <Card title={t('analysisStructureCard.trainingStructure')}>
        <EmptyState title={t('analysisStructureCard.noTrainingRecordsPeriod')} description={t('analysisStructureCard.onceYouImportOr')} />
      </Card>
    );
  }

  return (
    <Card title={t('analysisStructureCard.trainingStructure')} description={t('analysisStructureCard.groupedActivityTypeShares')}>
      <div className="space-y-3">
        {data.items.map((item) => (
          <div key={item.activity_type}>
            <div className="flex items-baseline justify-between gap-2">
              <span className="text-body text-ink">{formatActivityType(item.activity_type)}</span>
              <span className="text-caption text-ink-secondary">{formatDecimal(item.distance_share, 1)}%</span>
            </div>
            <div className="mt-1 h-2 w-full rounded bg-neutral-soft">
              <div
                className="h-2 rounded bg-emerald-400/80"
                style={{ width: `${Math.min(100, Math.max(0, item.distance_share))}%` }}
              />
            </div>
            <p className="mt-1 text-[11px] text-ink-muted">
              {t('analysisStructureCard.activitiesAvgPace', { v1: formatCount(item.activity_count), v2: formatDistanceMeters(item.total_distance_m), v3: ' ', v4: formatDuration(item.total_duration_s), v5: formatPace(item.avg_pace_s_per_km) })}
            </p>
          </div>
        ))}
      </div>
      <p className="mt-3 text-[11px] text-ink-muted">
        {t('analysisStructureCard.samplesDefinition', { sample_size: data.sample_size, metric_definition_ref: data.metric_definition_ref })}
      </p>
    </Card>
  );
}
