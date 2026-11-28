import { useMemo } from 'react';
import type { EChartsOption } from 'echarts';
import type { ApiError } from '../../api/client';
import type { AnalysisSummary, AnalysisVolume } from '../../api/types';
import type {
  AnalysisGroupBy,
  AnalysisMetricKey,
  AnalysisSlot,
} from '../../lib/analysis';
import {
  ANALYSIS_METRICS,
  formatBucketMetricValue,
  formatMetricValue,
  formatPeriodBounds,
  metricBucketValue,
  summaryMetricValue,
} from '../../lib/analysis';
import {
  EMPTY_VALUE,
  formatPercent,
  formatTimeZoneLabel,
  resolveTimeZone,
} from '../../lib/format';
import { buildAnalysisChartOption } from '../../charts/analysisChart';
import { useChartPalette } from '../../theme/useChartPalette';
import EChart from '../../charts/EChart';
import Card from '../../components/Card';
import EmptyState from '../../components/EmptyState';
import PeriodBadge from '../../components/PeriodBadge';
import Skeleton from '../../components/Skeleton';
import AnalysisErrorMessage from './AnalysisErrorMessage';
import { useI18n } from '../../i18n';

export interface AnalysisTrendCardProps {
  metric: AnalysisMetricKey;
  summary: AnalysisSummary | null;
  volume: AnalysisVolume | null;
  slots: AnalysisSlot[];
  groupBy: AnalysisGroupBy;
  loading: boolean;
  volumeLoading: boolean;
  summaryError: ApiError | null;
  volumeError: ApiError | null;
  available: boolean;
  onRetry: () => void;
}

/**
 * 分析主图卡：约 2/3 宽。
 * 主数字来自 Summary，趋势序列来自 VolumeBucket；两者共用 as_of 与时区。
 */
export default function AnalysisTrendCard({
  metric,
  summary,
  volume,
  slots,
  groupBy,
  loading,
  volumeLoading,
  summaryError,
  volumeError,
  available,
  onRetry,
}: AnalysisTrendCardProps) {
  const { t, locale } = useI18n();
  const palette = useChartPalette();
  const definition = ANALYSIS_METRICS.find((item) => item.key === metric) ?? ANALYSIS_METRICS[0];
  const timeZone = resolveTimeZone(summary?.timezone).timeZone;
  const noActivities = summary?.activity_count === 0;
  const value = summaryMetricValue(summary, metric);
  const cumulativeHrCoverage = summary?.hr_coverage;

  const chartOption: EChartsOption = useMemo(
    // locale 变化时重建（序列名与提示框文本随语言）
    () => buildAnalysisChartOption(metric, slots, groupBy, palette),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [metric, slots, groupBy, palette, locale],
  );

  const allNull = slots.length > 0 && slots.every((slot) => metricBucketValue(slot.bucket, metric) === null);
  const chartEmpty = !available || !volume || slots.length === 0 || allNull || Boolean(volumeError);

  return (
    <Card
      title={t('analysisTrendCard.trend', { label: definition.label })}
      description={t('analysisTrendCard.bucketedBackendBucketsMapped', { v1: groupBy === 'day' ? t('analysisTrendCard.day') : groupBy === 'week' ? t('analysisTrendCard.week') : groupBy === 'year' ? t('analysisTrendCard.year') : t('analysisTrendCard.month') })}
      actions={summary ? <PeriodBadge partial={summary.partial_period} /> : null}
    >
      {loading ? (
        <Skeleton lines={7} />
      ) : summaryError ? (
        <AnalysisErrorMessage error={summaryError} onRetry={onRetry} title={t('analysisTrendCard.failedLoadAnalysisSummary')} />
      ) : summary ? (
        <div className="space-y-5">
          <div className="flex flex-col gap-3 border-b border-line pb-4 md:flex-row md:items-end md:justify-between">
            <div className="min-w-0">
              <p className="text-caption text-ink-muted">{t('analysisTrendCard.coreValueCurrentPeriod')}</p>
              <div className="mt-1 flex items-baseline gap-2">
                <span className="tabular text-metric-lg font-medium text-ink">
                  {formatMetricValue(metric, value)}
                </span>
              </div>
              <p className="mt-2 text-caption text-ink-secondary">
                {formatPeriodBounds(summary)} · {timeZone}
              </p>
            </div>
            <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-caption text-ink-muted md:grid-cols-3">
              <div>
                <dt>{t('analysisTrendCard.dataSample')}</dt>
                <dd className="tabular text-ink-secondary">
                  {t('analysisTrendCard.activitiesBackendBuckets', { activity_count: summary.activity_count, v2: volume?.buckets.length ?? 0 })}
                </dd>
              </div>
              <div>
                <dt>{t('analysisTrendCard.definition')}</dt>
                <dd className="font-mono text-ink-secondary">{summary.algorithm_version}</dd>
              </div>
              <div>
                <dt>{t('analysisTrendCard.periodStatus')}</dt>
                <dd className="text-ink-secondary">
                  {summary.partial_period ? t('analysisTrendCard.progress') : t('common.period.complete')}
                </dd>
              </div>
            </dl>
          </div>

          {noActivities ? (
            <EmptyState
              title={t('analysisTrendCard.noRunningActivitiesScope')}
              description={t('analysisTrendCard.noTrendValuesShow')}
              hint={`${definition.source} · ${formatPeriodBounds(summary)}`}
              compact
            />
          ) : !available ? (
            <EmptyState
              title={t('analysisTrendCard.trendCurrentlyUnavailable', { label: definition.label })}
              description={t('analysisTrendCard.backendVolumebucketCurrentPeriod')}
              hint={definition.field}
              compact
            />
          ) : volumeError ? (
            <AnalysisErrorMessage error={volumeError} onRetry={onRetry} title={t('analysisTrendCard.failedLoadTrendBuckets')} />
          ) : volumeLoading ? (
            <Skeleton lines={5} />
          ) : (
            <div className="transition-opacity duration-200 motion-reduce:transition-none">
              <EChart
                option={chartOption}
                height={300}
                empty={chartEmpty}
                emptyTitle={t('analysisTrendCard.noBackendBucketsPlot')}
                emptyHint={t('analysisTrendCard.emptyBucketsNotZero')}
                ariaLabel={t('analysisTrendCard.trendChartPeriodTime', { label: definition.label, v2: formatPeriodBounds(summary), timeZone })}
              />
            </div>
          )}

          <div className="grid gap-2 border-t border-line pt-3 text-[11px] text-ink-muted md:grid-cols-3">
            <p>
              {t('analysisTrendCard.metric')}<span className="text-ink-secondary">{definition.label}</span> · {definition.unit}
            </p>
            <p>
              {t('analysisTrendCard.source')}<span className="font-mono text-ink-secondary">{definition.source}</span>
            </p>
            <p>
              {t('analysisTrendCard.timeZone')}<span className="text-ink-secondary">{formatTimeZoneLabel(resolveTimeZone(summary.timezone))}</span>
              {metric === 'hr' ? t('analysisTrendCard.activityLevelCoverage', { v1: formatPercent(cumulativeHrCoverage) }) : null}
            </p>
          </div>

          <details className="rounded-card border border-line bg-surface-sunken" data-testid="analysis-data-table">
            <summary className="cursor-pointer px-3 py-2 text-caption text-ink-secondary">
              {t('analysisTrendCard.viewAccessibleDataTable')}
            </summary>
            <div className="max-h-64 overflow-auto border-t border-line">
              <table className="w-full border-collapse text-left text-[11px]">
                <thead className="sticky top-0 bg-surface-raised text-ink-muted">
                  <tr>
                    <th className="px-3 py-2 font-medium">{t('trainingCalendarCard.period')}</th>
                    <th className="px-3 py-2 font-medium">{t('analysisTrendCard.value')}</th>
                    <th className="px-3 py-2 font-medium">{t('analysisTrendCard.activitySample')}</th>
                    {metric === 'hr' ? <th className="px-3 py-2 font-medium">{t('hrCoverage.coverageLabel')}</th> : null}
                  </tr>
                </thead>
                <tbody>
                  {slots.map((slot) => (
                    <tr key={slot.key} className="border-t border-line/60">
                      <td className="px-3 py-2 text-ink-secondary">{slot.fullLabel}</td>
                      <td className="tabular px-3 py-2 text-ink">
                        {formatBucketMetricValue(metric, slot.bucket)}
                      </td>
                      <td className="tabular px-3 py-2 text-ink-muted">
                        {slot.bucket ? t('analysisSummaryPanel.text', { activity_count: slot.bucket.activity_count }) : EMPTY_VALUE}
                      </td>
                      {metric === 'hr' ? (
                        <td className="tabular px-3 py-2 text-ink-muted">
                          {slot.bucket ? formatPercent(slot.bucket.hr_coverage) : EMPTY_VALUE}
                        </td>
                      ) : null}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </details>
        </div>
      ) : (
        <Skeleton lines={5} />
      )}
    </Card>
  );
}
