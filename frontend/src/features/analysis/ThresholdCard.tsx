import { useMemo } from 'react';
import type { EChartsOption } from 'echarts';
import { Link } from 'react-router-dom';
import { getAnalysisThreshold } from '../../api/analysis';
import type { AnalysisQuery, ThresholdAnalysis } from '../../api/types';
import EChart from '../../charts/EChart';
import Card from '../../components/Card';
import EmptyState from '../../components/EmptyState';
import Skeleton from '../../components/Skeleton';
import { useApi } from '../../hooks/useApi';
import {
  formatActivityType,
  formatDateTimeInTimeZone,
  formatDecimal,
  formatPace,
  formatSource,
} from '../../lib/format';
import AnalysisErrorMessage from './AnalysisErrorMessage';
import { useI18n, translate } from '../../i18n';

export function formatThresholdDuration(seconds: number | null): string {
  if (seconds === null || seconds <= 0) return '—';
  // 先按分钟取整再拆分，避免 3599 秒被显示成「60 分」这种进位错误。
  const totalMinutes = Math.round(seconds / 60);
  const hours = Math.floor(totalMinutes / 60);
  const minutes = totalMinutes % 60;
  return hours > 0 ? translate('thresholdCard.hMin', { hours, minutes }) : translate('thresholdCard.min', { minutes });
}

function confidenceLabel(value: ThresholdAnalysis['summary']['confidence']): string {
  return { high: translate('performanceCard.high'), medium: translate('performanceCard.medium'), low: translate('performanceCard.low'), unknown: translate('thresholdCard.notAssessable') }[value];
}

function precisionLabel(precision: 'measured' | 'approximate' | null): string {
  if (precision === 'measured') return translate('thresholdCard.perSampleMeasured');
  if (precision === 'approximate') return translate('thresholdCard.avgHrApproximation');
  return translate('thresholdCard.notComputable');
}

function warningText(code: string): string {
  return (
    {
      LTHR_ABOVE_HR_MAX: translate('thresholdCard.lthrAboveConfiguredMaximum'),
      LTHR_BELOW_HR_REST: translate('thresholdCard.lthrBelowRestingHeart'),
      LTHR_OUT_OF_RANGE: translate('thresholdCard.lthrOutsideValid30'),
    }[code] ?? code
  );
}

/** 秒 → “X 分 Y 秒”；图表与提示统一使用这一口径。 */
export function formatThresholdClock(seconds: number | null): string {
  if (seconds === null || !Number.isFinite(seconds)) return '—';
  const total = Math.max(0, Math.round(seconds));
  const minutes = Math.floor(total / 60);
  return translate('thresholdCard.minutesSeconds', { minutes, seconds: total % 60 });
}

/**
 * 阈值暴露图：后端返回的统计仍是原始秒数，纵轴统一按累计分钟绘制（整数刻度），
 * 提示框再换算回 X 分 Y 秒。同一时间只呈现一种单位，不并存秒/小时两套刻度。
 */
function options(data: ThresholdAnalysis): EChartsOption {
  const minutesOf = (seconds: number | undefined) => (typeof seconds === 'number' ? seconds / 60 : 0);
  return {
    aria: { enabled: true },
    tooltip: {
      trigger: 'axis',
      renderMode: 'richText',
      valueFormatter: (value) =>
        typeof value === 'number' ? formatThresholdClock(value * 60) : translate('thresholdCard.noData'),
    },
    legend: { data: [translate('thresholdCard.perSampleMeasured'), translate('thresholdCard.avgHrApproximation')], top: 0 },
    grid: { left: 48, right: 16, top: 36, bottom: 28 },
    xAxis: {
      type: 'category',
      data: data.bands.map((band) => band.label),
      axisLabel: { hideOverlap: true },
    },
    yAxis: {
      type: 'value',
      name: translate('thresholdCard.axisMinutes'),
      minInterval: 1,
      nameGap: 16,
      axisLabel: { formatter: (value: number) => formatDecimal(value, 0) },
    },
    series: [
      {
        type: 'bar',
        name: translate('thresholdCard.perSampleMeasured'),
        stack: 'exposure',
        data: data.bands.map((band) => minutesOf(data.exposure.measured.seconds_by_band[band.id])),
        itemStyle: { opacity: 0.9 },
      },
      {
        type: 'bar',
        name: translate('thresholdCard.avgHrApproximation'),
        stack: 'exposure',
        data: data.bands.map((band) => minutesOf(data.exposure.approximate.seconds_by_band[band.id])),
        itemStyle: { opacity: 0.45 },
      },
    ],
  };
}

export default function ThresholdCard({ query }: { query: AnalysisQuery }) {
  const { t, locale } = useI18n();
  const { data, loading, error, reload } = useApi(
    () => getAnalysisThreshold(query),
    [query.range, query.start, query.end, query.as_of, query.include_simulated],
  );
  const chart = useMemo(() => (data ? options(data) : {}), [data, locale]);

  return (
    <Card
      title={t('thresholdCard.lactateThresholdLthr')}
      description={t('thresholdCard.usesOnlyLthrYou')}
    >
      {loading ? (
        <div role="status" aria-label={t('thresholdCard.loadingLactateThresholdAnalysis')}><Skeleton lines={6} /></div>
      ) : error ? (
        <AnalysisErrorMessage error={error} title={t('thresholdCard.failedLoadLactateThreshold')} onRetry={reload} />
      ) : !data ? (
        <p className="text-caption text-ink-muted">{t('thresholdCard.noDataYet')}</p>
      ) : (
        <>
          {data.vendor_estimates?.length ? (
            <ul className="mb-4 grid gap-2 sm:grid-cols-2">
              {data.vendor_estimates.map((row) => (
                <li key={row.source_type + row.metric_code} className="rounded-panel border border-line px-3 py-2 text-caption">
                  <p className="text-ink-muted">{formatSource(row.source_type)} · {t('thresholdCard.deviceThresholdEstimate')}</p>
                  <p>{row.unit === 'bpm'
                    ? `${t('thresholdCard.lactateThresholdHeartRate')} ${row.value} bpm`
                    : `${t('thresholdCard.thresholdPace')} ${formatPace(row.value)}/km`}</p>
                  <p className="text-ink-muted">{row.measured_at ? formatDateTimeInTimeZone(row.measured_at, data.timezone) : row.local_date}</p>
                </li>
              ))}
            </ul>
          ) : (
            <div className="mb-3 space-y-1 text-caption text-ink-muted">
              <p>{t('thresholdCard.thresholdPace')} · <span>{t('thresholdCard.unavailable', { reason: data.threshold_pace.reason })}</span></p>
              <p>{t('thresholdCard.deviceThresholdEstimate')} · <span>{t('thresholdCard.unavailable', { reason: data.device_estimate.reason })}</span></p>
            </div>
          )}
          <p className="mb-3 text-caption text-ink-muted">
            {t('thresholdCard.labLactateThreshold')} · <span>{t('thresholdCard.unavailable', { reason: data.lab_measurement.reason })}</span>
          </p>
          {!data.lthr.available ? (
        <div className="rounded-panel border border-line bg-surface-sunken px-4 py-3 text-caption text-ink-secondary">
          <p className="mb-1 font-medium text-ink">{t('thresholdCard.lactateThresholdHeartRate')}</p>
          <p className="mb-2 text-ink-muted">{data.lthr.note}</p>
          <Link to="/settings" className="text-accent underline-offset-2 hover:underline">
            {t('thresholdCard.goSettingsSetHr')}
          </Link>
        </div>
      ) : (
        <>
          <div className="mb-3 flex flex-wrap items-end gap-3">
            <div>
              <p className="text-caption text-ink-muted">{t('thresholdCard.lactateThresholdHeartRate2')}</p>
              <p className="font-mono text-2xl font-semibold text-ink">
                {data.lthr.bpm} <span className="text-caption font-normal">bpm</span>
              </p>
            </div>
            <span className="rounded-full border border-line bg-surface-sunken px-2 py-0.5 text-[11px] text-ink-secondary">
              {t('thresholdCard.userEnteredNotLab')}
            </span>
            <span className="text-[11px] text-ink-muted">
              {t('thresholdCard.dataConfidence', { v1: confidenceLabel(data.summary.confidence) })}
            </span>
          </div>

          {data.lthr.warnings.length > 0 && (
            <ul className="mb-3 list-disc pl-5 text-[11px] text-ink-secondary">
              {data.lthr.warnings.map((code) => (
                <li key={code}>{warningText(code)}</li>
              ))}
            </ul>
          )}

          <div className="mb-3 grid grid-cols-2 gap-2 text-caption md:grid-cols-4">
            <div className="rounded-panel border border-line px-3 py-2">
              <p className="text-ink-muted">{t('thresholdCard.lthrAtLeast90PerSample')}</p>
              <p className="font-mono text-body font-semibold text-ink">
                {formatThresholdDuration(data.summary.measured_time_at_or_above_lthr_s)}
              </p>
            </div>
            <div className="rounded-panel border border-line px-3 py-2">
              <p className="text-ink-muted">{t('thresholdCard.lthrAtLeast90AvgHr')}</p>
              <p className="font-mono text-body font-semibold text-ink">
                {formatThresholdDuration(data.summary.approximate_time_at_or_above_lthr_s)}
              </p>
            </div>
            <div className="rounded-panel border border-line px-3 py-2">
              <p className="text-ink-muted">{t('thresholdCard.measuredApproximateActivities')}</p>
              <p className="font-mono text-body font-semibold text-ink">
                {data.summary.measured_count} / {data.summary.approximate_count}
              </p>
            </div>
            <div className="rounded-panel border border-line px-3 py-2">
              <p className="text-ink-muted">{t('thresholdCard.measuredDurationShare')}</p>
              <p className="font-mono text-body font-semibold text-ink">
                {formatDecimal(data.summary.measured_time_share * 100, 0)}%
              </p>
            </div>
          </div>

          <EChart
            option={chart}
            height={240}
            empty={data.exposure.combined.total_seconds === 0}
            emptyTitle={t('thresholdCard.noUsableHeartRate')}
            emptyHint={t('thresholdCard.activitiesNeedPerSample')}
            ariaLabel={t('thresholdCard.heartRateExposureBand', { timezone: data.timezone })}
          />



          {data.activities.length === 0 ? (
            <EmptyState title={t('thresholdCard.noAnalyzableActivitiesSelected')} compact />
          ) : (
            <div className="mt-3 overflow-x-auto">
              <table className="w-full text-left text-caption">
                <thead>
                  <tr className="text-ink-muted">
                    <th scope="col" className="py-1 pr-3 font-medium">{t('activities.colStart')}</th>
                    <th scope="col" className="py-1 pr-3 font-medium">{t('activities.colDuration')}</th>
                    <th scope="col" className="py-1 pr-3 font-medium">{t('thresholdCard.avgHr')}</th>
                    <th scope="col" className="py-1 pr-3 font-medium">≥90% LTHR</th>
                    <th scope="col" className="py-1 pr-3 font-medium">{t('thresholdCard.precision')}</th>
                    <th scope="col" className="py-1 font-medium">{t('thresholdCard.dominantBandNote')}</th>
                  </tr>
                </thead>
                <tbody>
                  {data.activities.slice(0, 15).map((item) => (
                    <tr key={item.activity_id} className="border-t border-line align-top">
                      <td className="py-1.5 pr-3">
                        <Link
                          to={'/activities/' + item.activity_id}
                          className="text-accent underline-offset-2 hover:underline"
                        >
                          {formatDateTimeInTimeZone(item.started_at, data.timezone)}
                        </Link>
                        <span className="block text-[11px] text-ink-muted">
                          {formatActivityType(item.activity_type)}
                        </span>
                      </td>
                      <td className="py-1.5 pr-3 font-mono">{formatDecimal(item.duration_s / 60, 0)} min</td>
                      <td className="py-1.5 pr-3 font-mono">{item.avg_hr ?? '—'}</td>
                      <td className="py-1.5 pr-3 font-mono">
                        {formatThresholdDuration(item.time_at_or_above_lthr_s)}
                      </td>
                      <td className="py-1.5 pr-3">
                        <span
                          className={
                            item.precision === 'measured'
                              ? 'rounded-full bg-accent-soft px-2 py-0.5 text-[11px] text-accent'
                              : 'rounded-full border border-line px-2 py-0.5 text-[11px] text-ink-muted'
                          }
                        >
                          {precisionLabel(item.precision)}
                        </span>
                      </td>
                      <td className="py-1.5 text-[11px] text-ink-muted">
                        {item.max_band ?? '—'}
                        {item.stream_coverage !== null
                          ? t('thresholdCard.sampleCoverage', { v1: formatDecimal(item.stream_coverage * 100, 0) })
                          : ''}
                        {item.reason_codes.length ? ` · ${item.reason_codes.join(t('listSeparator.enumeration'))}` : ''}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {data.activity_items_truncated && (
                <p className="mt-2 text-[11px] text-ink-muted">
                  {t('thresholdCard.showingOnlyFirstActivities', { length: data.activities.length, activity_items_total: data.activity_items_total })}
                </p>
              )}
            </div>
          )}

          <p className="mt-3 text-[11px] leading-relaxed text-ink-muted">
            {t('thresholdCard.definitionLthrBaselineYou', { metric_definition_ref: data.metric_definition_ref, algorithm_version: data.algorithm_version })}
          </p>
        </>
          )}
        </>
      )}
    </Card>
  );
}
