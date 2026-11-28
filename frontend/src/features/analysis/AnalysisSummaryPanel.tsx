import type { ApiError } from '../../api/client';
import type { AnalysisSummary } from '../../api/types';
import {
  EMPTY_VALUE,
  formatDistanceMeters,
  formatDuration,
  formatHeartRate,
  formatPace,
  formatPercent,
} from '../../lib/format';
import Card from '../../components/Card';
import EmptyState from '../../components/EmptyState';
import PeriodBadge from '../../components/PeriodBadge';
import Skeleton from '../../components/Skeleton';
import AnalysisErrorMessage from './AnalysisErrorMessage';
import { useI18n } from '../../i18n';

export interface AnalysisSummaryPanelProps {
  summary: AnalysisSummary | null;
  loading: boolean;
  error: ApiError | null;
  onRetry: () => void;
}

interface RowProps {
  label: string;
  value: string;
  hint?: string;
}

function Row({ label, value, hint }: RowProps) {
  return (
    <div className="flex items-baseline justify-between gap-3 border-b border-line/60 py-2 last:border-b-0">
      <dt className="text-caption text-ink-muted">{label}</dt>
      <dd className="text-right">
        <span className="tabular text-body text-ink">{value}</span>
        {hint ? <span className="ml-1 text-[11px] text-ink-muted">{hint}</span> : null}
      </dd>
    </div>
  );
}

/** 右侧周期摘要：只显示后端 Summary 已提供的绝对值，不补算缺失字段。 */
export default function AnalysisSummaryPanel({
  summary,
  loading,
  error,
  onRetry,
}: AnalysisSummaryPanelProps) {
  const { t } = useI18n();
  const noActivities = summary?.activity_count === 0;

  return (
    <Card
      title={t('analysisSummaryPanel.periodSummary')}
      description={t('analysisSummaryPanel.absoluteValuesBackendSummary')}
      actions={summary ? <PeriodBadge partial={summary.partial_period} /> : null}
      padding="sm"
    >
      {loading ? (
        <Skeleton lines={5} />
      ) : error ? (
        <AnalysisErrorMessage error={error} onRetry={onRetry} title={t('analysisSummaryPanel.failedLoadSummary')} />
      ) : summary ? (
        noActivities ? (
          <EmptyState
            title={t('analysisSummaryPanel.noActivitiesPeriod')}
            description={t('analysisSummaryPanel.summaryStaysEmptyActivity')}
            hint="/analysis/summary"
            compact
          />
        ) : (
          <dl>
            <Row label={t('distanceDistributionCard.activities')} value={t('analysisSummaryPanel.text', { activity_count: summary.activity_count })} />
            <Row label={t('analysisSummaryPanel.totalDistance')} value={`${formatDistanceMeters(summary.total_distance_m)} km`} />
            <Row label={t('analysisSummaryPanel.totalDuration')} value={formatDuration(summary.total_duration_s)} />
            <Row
              label={t('dashboard.weightedPace')}
              value={summary.avg_pace_s_per_km === null ? EMPTY_VALUE : `${formatPace(summary.avg_pace_s_per_km)} /km`}
              hint={summary.avg_pace_method}
            />
            <Row
              label={t('dashboard.avgHr')}
              value={
                summary.avg_hr_exact === null && summary.avg_hr === null
                  ? EMPTY_VALUE
                  : `${formatHeartRate(summary.avg_hr_exact ?? summary.avg_hr)} bpm`
              }
              hint={summary.hr_valid_count ? t('analysisSummaryPanel.valid', { hr_valid_count: summary.hr_valid_count }) : undefined}
            />
            <Row
              label={t('analysisSummaryPanel.heartRateCoverage')}
              value={formatPercent(summary.hr_coverage)}
              hint={t('analysisSummaryPanel.activityLevelSummary')}
            />
          </dl>
        )
      ) : (
        <Skeleton lines={5} />
      )}
      {summary ? (
        <p className="mt-3 border-t border-line pt-3 text-[11px] text-ink-muted">
          {t('analysisSummaryPanel.periodRange', { v1: summary.range_start_local.slice(0, 10), v2: summary.range_end_local.slice(0, 10), v3: summary.partial_period ? t('analysisSummaryPanel.upAsNaturalPeriod') : t('analysisSummaryPanel.completePeriod') })}
        </p>
      ) : null}
    </Card>
  );
}
