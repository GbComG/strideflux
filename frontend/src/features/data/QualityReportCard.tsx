import type { ApiError } from '../../api/client';
import type { QualityReport } from '../../api/data';
import { formatPercent } from '../../lib/format';
import Card from '../../components/Card';
import EmptyState from '../../components/EmptyState';
import Skeleton from '../../components/Skeleton';
import AnalysisErrorMessage from '../analysis/AnalysisErrorMessage';
import { useI18n } from '../../i18n';

export interface QualityReportCardProps {
  data: QualityReport | null;
  loading: boolean;
  error: ApiError | null;
  onRetry: () => void;
}

interface Row {
  label: string;
  count: number;
  hint: string;
}

/**
 * 数据质量：只展示后端计数（缺心率 / 脏心率 / 零距离），不做推断也不改数据。
 */
export default function QualityReportCard({ data, loading, error, onRetry }: QualityReportCardProps) {
  const { t } = useI18n();
  if (loading) return <Card title={t('dataPage.qualityTitle')}><Skeleton lines={4} /></Card>;
  if (error) return <AnalysisErrorMessage error={error} onRetry={onRetry} title={t('qualityReportCard.failedLoadDataQuality')} />;
  if (!data) return null;
  if (data.total === 0) {
    return (
      <Card title={t('dataPage.qualityTitle')}>
        <EmptyState title={t('qualityReportCard.noTrainingRecordsYet')} description={t('qualityReportCard.importOrManuallyAdd')} />
      </Card>
    );
  }

  const rows: Row[] = [
    { label: t('qualityReportCard.missingAverageHr'), count: data.missing_avg_hr, hint: t('qualityReportCard.excludedHrZoneIntensity') },
    { label: t('qualityReportCard.missingMaxHr'), count: data.missing_max_hr, hint: t('qualityReportCard.hasAverageHrBut') },
    { label: t('qualityReportCard.implausibleHeartRate'), count: data.invalid_hr, hint: t('qualityReportCard.averageHrOutside40') },
    { label: t('qualityReportCard.zeroDistance'), count: data.zero_distance, hint: t('qualityReportCard.excludedPaceVolume') },
  ];

  return (
    <Card
      title={t('qualityReportCard.dataQualityWorkouts', { total: data.total })}
      description={t('qualityReportCard.onlyCountsWhetherRecords')}
    >
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {rows.map((row) => (
          <div key={row.label} className="rounded-control border border-line bg-surface-sunken px-3 py-2">
            <p className="text-caption text-ink-secondary">{row.label}</p>
            <p className="mt-1 text-body font-semibold text-ink">
              {row.count}
              <span className="ml-1 text-caption text-ink-muted">
                / {data.total} · {formatPercent(row.count / data.total)}
              </span>
            </p>
            <p className="mt-1 text-[11px] text-ink-muted">{row.hint}</p>
          </div>
        ))}
      </div>

      <div className="mt-3 flex flex-wrap gap-2">
        {data.by_type.map((item) => (
          <span
            key={item.activity_type}
            className="rounded-badge bg-neutral-soft px-2 py-1 text-caption text-ink-secondary"
          >
            {item.activity_type} · {item.count}
          </span>
        ))}
      </div>
    </Card>
  );
}
