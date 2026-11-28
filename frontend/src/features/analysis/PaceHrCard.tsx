import { useMemo } from 'react';
import type { EChartsOption } from 'echarts';
import { getAnalysisPaceHr } from '../../api/analysis';
import type { AnalysisQuery, AnalysisPaceHr } from '../../api/types';
import EChart from '../../charts/EChart';
import Card from '../../components/Card';
import EmptyState from '../../components/EmptyState';
import Skeleton from '../../components/Skeleton';
import { useApi } from '../../hooks/useApi';
import { formatCount, formatDateTimeInTimeZone, formatPace } from '../../lib/format';
import AnalysisErrorMessage from './AnalysisErrorMessage';
import { useI18n, type MessageKey, type TFunction } from '../../i18n';

/** 散点图只画跑步类活动；名称复用活动模块的 activityTypes 键，随语言切换。 */
const TYPE_KEYS: Record<string, MessageKey> = {
  running: 'activityTypes.running',
  trail_running: 'activityTypes.trailRunning',
  treadmill_running: 'activityTypes.treadmillRunning',
};

function scatter(data: AnalysisPaceHr, t: TFunction): EChartsOption {
  return {
    aria: { enabled: true },
    tooltip: { trigger: 'item', renderMode: 'richText', formatter: (item: unknown) => {
      const { value } = item as { value: [number, number, string] };
      return [formatDateTimeInTimeZone(value[2], data.timezone), formatPace(value[0]) + ' /km',
        value[1] + ' bpm'].join('\n');
    } },
    legend: { show: true },
    grid: { top: 45, right: 38, left: 60, bottom: 45 },
    xAxis: { type: 'value', name: '/km', scale: true, inverse: true,
      axisLabel: { formatter: (value: number) => formatPace(value) } },
    yAxis: { type: 'value', name: 'bpm', scale: true },
    series: Object.entries(TYPE_KEYS).map(([type, key]) => ({
      name: t(key), type: 'scatter', symbolSize: 7,
      data: data.points.filter((point) => point.activity_type === type)
        .map((point) => [point.pace_s_per_km, point.avg_hr, point.started_at]),
    })),
  };
}

export default function PaceHrCard({ query }: { query: AnalysisQuery }) {
  const { t } = useI18n();
  const { data, loading, error, reload } = useApi(() => getAnalysisPaceHr(query),
    [query.range, query.start, query.end, query.as_of, query.include_simulated]);
  const option = useMemo(() => data ? scatter(data, t) : {}, [data, t]);
  return (
    <Card title={t('paceHrCard.paceHeartRate')} description={t('paceHrCard.eachDotOneRun')}>
      {loading ? <div role="status" aria-label={t('paceHrCard.loadingPaceHeartRate')}><Skeleton lines={4} /></div>
        : error ? <AnalysisErrorMessage title={t('paceHrCard.failedLoadPaceHeart')} error={error} onRetry={reload} />
        : !data?.points.length ? <EmptyState title={t('paceHrCard.noActivitiesPaceHeart')} compact />
        : <>
          <p className="text-caption text-ink-secondary">
            {t('paceHrCard.activities', { v1: formatCount(data.points.length), v2: formatCount(data.sample_size), timezone: data.timezone })}
          </p>
          <EChart height={260} option={option} ariaLabel={t('paceHrCard.scatterChartActivityPace')} />
        </>}
    </Card>
  );
}
