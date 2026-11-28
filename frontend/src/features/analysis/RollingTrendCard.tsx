import { useId, useMemo, useState } from 'react';
import type { EChartsOption } from 'echarts';
import { getAnalysisTrend } from '../../api/analysis';
import type { AnalysisQuery, TrendMetric, TrendWindow, AnalysisTrend } from '../../api/types';
import EChart from '../../charts/EChart';
import Card from '../../components/Card';
import EmptyState from '../../components/EmptyState';
import Skeleton from '../../components/Skeleton';
import { useApi } from '../../hooks/useApi';
import { formatDateTimeInTimeZone } from '../../lib/format';
import { formatMetricAxisValue, formatMetricValue } from '../../lib/analysis';
import AnalysisErrorMessage from './AnalysisErrorMessage';
import { useI18n, translate } from '../../i18n';

function metricLabel(metric: TrendMetric): string {
  return {
    distance: translate('rollingTrendCard.distance'),
    pace: translate('rollingTrendCard.weightedPace'),
    hr: translate('rollingTrendCard.durationWeightedHeartRate'),
  }[metric];
}
const UNITS = { distance: 'km', pace: '/km', hr: 'bpm' } as const;

function plotValue(metric: TrendMetric, value: number | null) {
  return metric === 'distance' && value !== null ? value / 1000 : value;
}

function formatTrendValue(metric: TrendMetric, value: number | null) {
  return metric === 'hr' && value !== null ? value + ' bpm' : formatMetricValue(metric, value);
}

function options(data: AnalysisTrend): EChartsOption {
  const { metric, points, timezone } = data;
  return {
    aria: { enabled: true },
    tooltip: { trigger: 'axis', renderMode: 'richText', valueFormatter: (v) =>
      typeof v === 'number' ? formatTrendValue(metric, v) : translate('thresholdCard.noData') },
    xAxis: {
      type: 'category',
      data: points.map((p) => formatDateTimeInTimeZone(p.end_local, timezone).split(' ')[0]),
      axisLabel: { hideOverlap: true },
    },
    yAxis: {
      type: 'value', name: UNITS[metric], inverse: metric === 'pace', scale: metric !== 'distance',
      axisLabel: { formatter: (value: number) => formatMetricAxisValue(metric, value) },
    },
    series: [{
      type: 'line', name: metricLabel(metric), connectNulls: false,
      data: points.map((p) => plotValue(metric, p.value)),
    }],
  };
}

function TrendResult({ query, window, metric }: {
  query: AnalysisQuery; window: TrendWindow; metric: TrendMetric;
}) {
  const { t, locale } = useI18n();
  const { data, error, loading, reload } = useApi(() => getAnalysisTrend({ ...query, window, metric }),
    [query.range, query.start, query.end, query.as_of, window, metric]);
  const chart = useMemo(() => data ? options(data) : {}, [data, locale]);

  if (loading) return <div role="status" aria-label={t('rollingTrendCard.loadingRollingTrend')}><Skeleton lines={5} /></div>;
  if (error) return <AnalysisErrorMessage error={error} onRetry={reload} title={t('rollingTrendCard.failedLoadRollingTrend')} />;
  if (!data || !data.points.some((point) => point.value !== null)) {
    return <EmptyState title={t('rollingTrendCard.noRollingTrendData')} compact />;
  }

  const bounds = (value: string) => formatDateTimeInTimeZone(value, data.timezone);
  return (
    <>
      <p className="text-caption text-ink-secondary">{t('rollingTrendCard.timeZoneEachPoint', { timezone: data.timezone, weeks: data.window_definition.weeks })}</p>
      <EChart option={chart} height={260} ariaLabel={t('rollingTrendCard.rollingTrendChartTime', { v1: metricLabel(data.metric), timezone: data.timezone })} />
      <details>
        <summary className="cursor-pointer text-caption text-ink-secondary">{t('rollingTrendCard.viewRollingWindowData')}</summary>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-caption">
            <thead><tr><th scope="col">{t('rollingTrendCard.startInclusive')}</th><th scope="col">{t('rollingTrendCard.endExclusive')}</th>
              <th scope="col">{t('analysisTrendCard.value')}</th><th scope="col">{t('rollingTrendCard.validActivities')}</th><th scope="col">{t('rollingTrendCard.windowStatus')}</th></tr></thead>
            <tbody>
              {data.points.map((p) => (
                <tr key={p.end_local}>
                  <td>{bounds(p.start_local)}</td><td>{bounds(p.end_local)}</td>
                  <td>{formatTrendValue(data.metric, plotValue(data.metric, p.value))}</td>
                  <td>{p.valid_count}</td><td>{p.partial ? t('rollingTrendCard.partial') : t('rollingTrendCard.complete')}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </>
  );
}

export default function RollingTrendCard({ query }: { query: AnalysisQuery }) {
  const { t } = useI18n();
  const [window, setWindow] = useState<TrendWindow>('4w');
  const [metric, setMetric] = useState<TrendMetric>('distance');
  const id = useId();
  const resultKey = JSON.stringify([query.range, query.start, query.end, query.as_of, window, metric]);
  return (
    <Card title={t('rollingTrendCard.rollingTrainingTrend')} description={t('rollingTrendCard.followsPagePeriodEach')}>
      <div className="mb-3 flex flex-wrap items-center gap-3 text-caption">
        <label htmlFor={id + '-window'}>{t('rollingTrendCard.rollingWindow')}</label>
        <select className="rounded-control border border-line bg-surface px-2 py-1"
          id={id + '-window'} value={window} onChange={(event) => setWindow(event.target.value as TrendWindow)}>
          <option value="4w">{t('rollingTrendCard.n4Weeks')}</option><option value="8w">{t('rollingTrendCard.n8Weeks')}</option><option value="12w">{t('rollingTrendCard.n12Weeks')}</option>
        </select>
        <label htmlFor={id + '-metric'}>{t('rollingTrendCard.rollingMetric')}</label>
        <select className="rounded-control border border-line bg-surface px-2 py-1"
          id={id + '-metric'} value={metric} onChange={(event) => setMetric(event.target.value as TrendMetric)}>
          <option value="distance">{t('rollingTrendCard.distance')}</option><option value="pace">{t('rollingTrendCard.weightedPace')}</option>
          <option value="hr">{t('rollingTrendCard.durationWeightedHeartRate')}</option>
        </select>
      </div>
      <TrendResult key={resultKey} query={query} window={window} metric={metric} />
    </Card>
  );
}
