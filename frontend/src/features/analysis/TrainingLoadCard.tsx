import { useId, useMemo } from 'react';
import type { EChartsOption } from 'echarts';
import { Link } from 'react-router-dom';
import { getAnalysisTrainingLoad } from '../../api/analysis';
import type { AnalysisQuery, ActivityTrainingLoad, AnalysisTrainingLoad } from '../../api/types';
import EChart from '../../charts/EChart';
import Card from '../../components/Card';
import EmptyState from '../../components/EmptyState';
import Skeleton from '../../components/Skeleton';
import { useApi } from '../../hooks/useApi';
import {
  formatActivityType,
  formatDateTimeInTimeZone,
  formatDecimal,
} from '../../lib/format';
import AnalysisErrorMessage from './AnalysisErrorMessage';
import { useI18n, translate } from '../../i18n';

/** AU 为相对负荷指数：展示层只保留整数，避免暗示绝对精度。 */
export function formatLoadAu(value: number | null): string {
  return formatDecimal(value, 0);
}

function precisionLabel(item: ActivityTrainingLoad): string {
  if (item.load_au === null) return translate('thresholdCard.notComputable');
  if (item.precision === 'measured') return translate('thresholdCard.perSampleMeasured');
  return translate('thresholdCard.avgHrApproximation');
}

function reasonText(item: ActivityTrainingLoad): string {
  if (!item.reason_codes.length) return '';
  return item.reason_codes.join(translate('listSeparator.enumeration'));
}

function options(data: AnalysisTrainingLoad): EChartsOption {
  const weeks = data.weeks;
  return {
    aria: { enabled: true },
    tooltip: {
      trigger: 'axis',
      renderMode: 'richText',
      valueFormatter: (value) => (typeof value === 'number' ? formatDecimal(value, 1) : translate('thresholdCard.noData')),
    },
    legend: { data: [translate('trainingLoadCard.weeklyLoadAu'), 'ACWR'], top: 0 },
    grid: { left: 44, right: 52, top: 36, bottom: 28 },
    xAxis: {
      type: 'category',
      data: weeks.map((week) => week.week_start_local.slice(5)),
      axisLabel: { hideOverlap: true },
    },
    yAxis: [
      {
        type: 'value',
        name: 'AU',
        axisLabel: { formatter: (value: number) => formatDecimal(value, 0) },
      },
      {
        type: 'value',
        name: 'ACWR',
        min: 0,
        max: 2,
        axisLabel: { formatter: (value: number) => formatDecimal(value, 1) },
      },
    ],
    series: [
      {
        type: 'bar',
        name: translate('trainingLoadCard.weeklyLoadAu'),
        data: weeks.map((week) =>
          week.load_au === null ? null : Number(formatDecimal(week.load_au, 1)),
        ),
        itemStyle: { opacity: 0.85 },
      },
      {
        type: 'line',
        name: 'ACWR',
        yAxisIndex: 1,
        connectNulls: false,
        data: weeks.map((week) => week.acwr),
        symbolSize: 6,
        lineStyle: { width: 1.5 },
      },
    ],
  };
}

export default function TrainingLoadCard({ query }: { query: AnalysisQuery }) {
  const { t, locale } = useI18n();
  const id = useId();
  const { data, loading, error, reload } = useApi(
    () => getAnalysisTrainingLoad(query),
    [query.range, query.start, query.end, query.as_of, query.include_simulated],
  );
  const chart = useMemo(() => (data ? options(data) : {}), [data, locale]);

  const description =
    t('trainingLoadCard.edwards5ZoneTrimp');

  return (
    <Card title={t('trainingLoadCard.trainingLoadPeriods')} description={description}>
      {loading ? (
        <div role="status" aria-label={t('trainingLoadCard.loadingTrainingLoad')}><Skeleton lines={6} /></div>
      ) : error ? (
        <AnalysisErrorMessage error={error} title={t('trainingMetrics.loadFailed')} onRetry={reload} />
      ) : !data ? (
        <p className="text-caption text-ink-muted">{t('thresholdCard.noDataYet')}</p>
      ) : !data.summary.profile_ready ? (
        <div className="rounded-panel border border-line bg-surface-sunken px-4 py-3 text-caption text-ink-secondary">
          <p className="mb-1 font-medium text-ink">{t('trainingLoadCard.heartRateBaselinesMissing')}</p>
          <p className="mb-2 text-ink-muted">{data.summary.missing_reason ?? t('trainingLoadCard.maximumHeartRateOther')}</p>
          <Link to="/settings" className="text-accent underline-offset-2 hover:underline">
            {t('trainingLoadCard.goSettingsSetHr')}
          </Link>
        </div>
      ) : (
        <>
          <div className="mb-3 grid grid-cols-2 gap-2 text-caption md:grid-cols-4">
            <div className="rounded-panel border border-line px-3 py-2">
              <p className="text-ink-muted">{t('trainingLoadCard.totalLoadRangeComputable')}</p>
              <p className="font-mono text-body font-semibold text-ink">
                {formatLoadAu(data.summary.total_load_au)} AU
              </p>
            </div>
            <div className="rounded-panel border border-line px-3 py-2">
              <p className="text-ink-muted">{t('trainingLoadCard.computableAllActivities')}</p>
              <p className="font-mono text-body font-semibold text-ink">
                {data.summary.computable_count} / {data.summary.activity_count}
              </p>
            </div>
            <div className="rounded-panel border border-line px-3 py-2">
              <p className="text-ink-muted">{t('trainingLoadCard.perSampleMeasuredAvg')}</p>
              <p className="font-mono text-body font-semibold text-ink">
                {data.summary.stream_measured_count} / {data.summary.avg_estimate_count}
              </p>
            </div>
            <div className="rounded-panel border border-line px-3 py-2">
              <p className="text-ink-muted">{t('trainingLoadCard.weekOverWeek4')}</p>
              <p className="font-mono text-body font-semibold text-ink">
                {data.change.week_over_week_pct === null
                  ? '—'
                  : `${data.change.week_over_week_pct > 0 ? '+' : ''}${data.change.week_over_week_pct}%`}
                {' / '}
                {data.change.four_week_block_pct === null
                  ? '—'
                  : `${data.change.four_week_block_pct > 0 ? '+' : ''}${data.change.four_week_block_pct}%`}
              </p>
            </div>
          </div>

          {data.summary.uncomputable_count > 0 && (
            <p className="mb-2 text-[11px] text-ink-muted">
              {t('trainingLoadCard.activitiesWithoutComputableHeart', { uncomputable_count: data.summary.uncomputable_count })}
            </p>
          )}

          <EChart
            option={chart}
            height={280}
            ariaLabel={t('trainingLoadCard.weeklyTrainingLoadAcwr', { timezone: data.timezone })}
          />

          <div className="mt-3 flex flex-wrap items-center gap-2 text-[11px] text-ink-secondary">
            <span className="rounded-full border border-line px-2 py-0.5">
              {data.load_model.units} · {data.load_model.id}
            </span>
            <span className="text-ink-muted">
              {t('trainingLoadCard.heartRateZoneModel', { v1: data.zone_model ?? t('trainingLoadCard.notSet'), v2: ' ', stream_coverage_threshold: data.load_model.stream_coverage_threshold })}
            </span>
          </div>

          {data.activities.length === 0 ? (
            <EmptyState title={t('trainingLoadCard.noRunningActivitiesSelected')} compact />
          ) : (
            <div className="mt-3 overflow-x-auto">
              <table className="w-full text-left text-caption">
                <thead>
                  <tr className="text-ink-muted">
                    <th scope="col" className="py-1 pr-3 font-medium">{t('activities.colStart')}</th>
                    <th scope="col" className="py-1 pr-3 font-medium">{t('activities.colDuration')}</th>
                    <th scope="col" className="py-1 pr-3 font-medium">{t('thresholdCard.avgHr')}</th>
                    <th scope="col" className="py-1 pr-3 font-medium">{t('trainingLoadCard.load')}</th>
                    <th scope="col" className="py-1 pr-3 font-medium">{t('thresholdCard.precision')}</th>
                    <th scope="col" className="py-1 font-medium">{t('trainingLoadCard.note')}</th>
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
                      <td className="py-1.5 pr-3 font-mono">{formatLoadAu(item.load_au)}</td>
                      <td className="py-1.5 pr-3">
                        <span
                          className={
                            item.precision === 'measured'
                              ? 'rounded-full bg-accent-soft px-2 py-0.5 text-[11px] text-accent'
                              : 'rounded-full border border-line px-2 py-0.5 text-[11px] text-ink-muted'
                          }
                        >
                          {precisionLabel(item)}
                        </span>
                      </td>
                      <td className="py-1.5 text-[11px] text-ink-muted">
                        {item.precision === 'measured' && item.max_zone
                          ? t('trainingLoadCard.main', { max_zone: item.max_zone })
                          : null}
                        {item.precision !== 'measured' && item.stream_coverage !== null
                          ? t('trainingLoadCard.sampleCoverage', { v1: formatDecimal(item.stream_coverage * 100, 0) })
                          : null}
                        {reasonText(item) ? ` · ${reasonText(item)}` : ''}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {data.activity_items_truncated && (
                <p className="mt-2 text-[11px] text-ink-muted">
                  {t('trainingLoadCard.showingOnlyLatestActivities', { length: data.activities.length, activity_items_total: data.activity_items_total })}
                </p>
              )}
            </div>
          )}

          <details className="mt-3" id={id}>
            <summary className="cursor-pointer text-caption text-ink-secondary">{t('trainingLoadCard.viewWeeklyLoadAcwr')}</summary>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-caption">
                <thead>
                  <tr className="text-ink-muted">
                    <th scope="col" className="py-1 pr-3 font-medium">{t('trainingLoadCard.weekStart')}</th>
                    <th scope="col" className="py-1 pr-3 font-medium">{t('trainingLoadCard.loadAu')}</th>
                    <th scope="col" className="py-1 pr-3 font-medium">{t('nav.activities')}</th>
                    <th scope="col" className="py-1 pr-3 font-medium">7d</th>
                    <th scope="col" className="py-1 pr-3 font-medium">28d</th>
                    <th scope="col" className="py-1 pr-3 font-medium">ACWR</th>
                    <th scope="col" className="py-1 font-medium">{t('performanceCard.status')}</th>
                  </tr>
                </thead>
                <tbody>
                  {data.weeks.map((week) => (
                    <tr key={week.week} className="border-t border-line">
                      <td className="py-1 pr-3">
                        {week.week_start_local}
                        {week.partial && <span className="ml-1 text-ink-muted">{t('trainingLoadCard.partial')}</span>}
                      </td>
                      <td className="py-1 pr-3 font-mono">{formatLoadAu(week.load_au)}</td>
                      <td className="py-1 pr-3 font-mono">{week.activity_count}</td>
                      <td className="py-1 pr-3 font-mono">{formatLoadAu(week.acute_7d_load_au)}</td>
                      <td className="py-1 pr-3 font-mono">{formatLoadAu(week.chronic_28d_load_au)}</td>
                      <td className="py-1 pr-3 font-mono">
                        {week.acwr === null ? '—' : formatDecimal(week.acwr, 2)}
                      </td>
                      <td className="py-1 text-[11px] text-ink-muted">
                        {week.acwr_status === 'within_reference'
                          ? t('trainingLoadCard.withinReferenceBand')
                          : week.acwr_status === 'above_reference'
                            ? t('trainingLoadCard.aboveReferenceBand')
                            : week.acwr_status === 'below_reference'
                              ? t('trainingLoadCard.belowReferenceBand')
                              : t('thresholdCard.notAssessable')}
                        {week.reason_codes.length ? ` · ${week.reason_codes.join(t('listSeparator.enumeration'))}` : ''}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </details>

          <p className="mt-3 text-[11px] leading-relaxed text-ink-muted">
            {t('trainingLoadCard.definitionAuRelativeTraining', { metric_definition_ref: data.metric_definition_ref, algorithm_version: data.algorithm_version, reference: data.load_model.reference })}
          </p>
        </>
      )}
    </Card>
  );
}
