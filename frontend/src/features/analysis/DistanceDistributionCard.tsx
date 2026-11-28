import { useMemo } from 'react';
import type { EChartsOption } from 'echarts';
import { getAnalysisDistribution } from '../../api/analysis';
import type { AnalysisQuery } from '../../api/types';
import EChart from '../../charts/EChart';
import Card from '../../components/Card';
import EmptyState from '../../components/EmptyState';
import Skeleton from '../../components/Skeleton';
import { useApi } from '../../hooks/useApi';
import AnalysisErrorMessage from './AnalysisErrorMessage';
import { useI18n } from '../../i18n';

export default function DistanceDistributionCard({ query }: { query: AnalysisQuery }) {
  const { t, locale } = useI18n();
  const { data, loading, error, reload } = useApi(() => getAnalysisDistribution(query),
    [query.range, query.start, query.end, query.as_of, query.include_simulated]);
  const option = useMemo<EChartsOption>(() => ({
    aria: { enabled: true },
    tooltip: { trigger: 'axis' },
    xAxis: {
      type: 'category', axisLabel: { rotate: 25, hideOverlap: true },
      data: data?.buckets.map(({ lower_m, upper_m }) =>
        upper_m === null ? '>' + lower_m / 1000 : '(' + lower_m / 1000 + ', ' + upper_m / 1000 + ']'),
    },
    yAxis: { type: 'value', name: t('distanceDistributionCard.activities'), minInterval: 1 },
    series: [{ type: 'bar', name: t('distanceDistributionCard.activities'), data: data?.buckets.map((bucket) => bucket.activity_count) }],
  }), [data, t, locale]);
  return (
    <Card title={t('distanceDistributionCard.runDistanceDistribution')} description={t('distanceDistributionCard.groupedDistancePerActivity')}>
      {loading ? <Skeleton lines={5} />
        : error ? <AnalysisErrorMessage error={error} title={t('distanceDistributionCard.failedLoadRunDistance')} onRetry={reload} />
        : !data?.valid_count ? <EmptyState title={t('distanceDistributionCard.noValidRunDistances')} compact />
        : <>
          <p className="text-caption text-ink-secondary">{t('distanceDistributionCard.activities2', { valid_count: data.valid_count, sample_size: data.sample_size, timezone: data.timezone })}</p>
          <EChart option={option} height={250} ariaLabel={t('distanceDistributionCard.runDistanceDistributionChart')} />
        </>}
    </Card>
  );
}
