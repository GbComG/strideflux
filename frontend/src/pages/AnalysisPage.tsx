import { useEffect, useMemo, useState } from 'react';
import type {
  AnalysisHr,
  AnalysisHrZones,
  AnalysisPace,
  AnalysisStructure,
  AnalysisSummary,
  AnalysisVolume,
} from '../api/types';
import {
  getAnalysisHr,
  getAnalysisHrZones,
  getAnalysisPace,
  getAnalysisStructure,
  getAnalysisSummary,
  getAnalysisVolume,
} from '../api/analysis';
import { useApi } from '../hooks/useApi';
import { publishUserTimeZone, useUserTimeZone } from '../hooks/useUserTimeZone';
import {
  ANALYSIS_RANGES,
  buildAnalysisSlots,
  buildPreviousPeriodWindow,
  formatPeriodBounds,
  metricAvailable,
  type AnalysisMetricKey,
  type AnalysisRangeKey,
} from '../lib/analysis';
import {
  formatDateTimeInTimeZone,
  resolveTimeZone,
} from '../lib/format';
import PageHeader from '../components/PageHeader';
import TimeZoneBadge from '../components/TimeZoneBadge';
import PeriodSelector from '../features/analysis/PeriodSelector';
import MetricSelector from '../features/analysis/MetricSelector';
import AnalysisTrendCard from '../features/analysis/AnalysisTrendCard';
import RollingTrendCard from '../features/analysis/RollingTrendCard';
import PaceHrCard from '../features/analysis/PaceHrCard';
import TrainingCalendarCard from '../features/analysis/TrainingCalendarCard';
import DistanceDistributionCard from '../features/analysis/DistanceDistributionCard';
import PersonalBestCard from '../features/analysis/PersonalBestCard';
import PerformanceCard from '../features/analysis/PerformanceCard';
import TrainingLoadCard from '../features/analysis/TrainingLoadCard';
import ThresholdCard from '../features/analysis/ThresholdCard';
import RecoveryCard from '../features/analysis/RecoveryCard';
import AnalysisSummaryPanel from '../features/analysis/AnalysisSummaryPanel';
import AnalysisHrZonesCard from '../features/analysis/AnalysisHrZonesCard';
import AnalysisPaceCard from '../features/analysis/AnalysisPaceCard';
import AnalysisHrCard from '../features/analysis/AnalysisHrCard';
import AnalysisStructureCard from '../features/analysis/AnalysisStructureCard';
import AnalysisDefinitionCard from '../features/analysis/AnalysisDefinitionCard';
import PeriodComparison from '../features/analysis/PeriodComparison';
import { useI18n } from '../i18n';

/**
 * B2-T2 专业统计分析页。
 *
 * 数据边界：
 * - Summary 与 Volume 都来自真实 FastAPI GET，共用页面启动时的 as_of；
 * - 周期选择只使用 B1 已支持的 year / 90d / month；
 * - 分桶与趋势值全部来自后端 VolumeBucket，前端不补零、不聚合、不推导变化率；
 * - 时区来自 Summary timezone，并写入 B2-T1.2 的共享时区缓存。
 */
export default function AnalysisPage() {
  const { t } = useI18n();
  const [rangeKey, setRangeKey] = useState<AnalysisRangeKey>('year');
  const [metric, setMetric] = useState<AnalysisMetricKey>('distance');
  // 固定本次页面会话的 as_of，保证 Summary 与 Volume 使用同一时间基准。
  const [asOf] = useState(() => new Date().toISOString());

  const period = ANALYSIS_RANGES.find((item) => item.key === rangeKey) ?? ANALYSIS_RANGES[0];

  // “近 12 个月”是滚动窗口：复用 /analysis/volume 的 custom 区间。
  const rollingWindow =
    rangeKey === '12m'
      ? {
          start: new Date(new Date(asOf).getTime() - 365 * 24 * 3600 * 1000).toISOString(),
          end: asOf,
        }
      : null;
  const rangeQuery = rollingWindow
    ? { range: 'custom' as const, start: rollingWindow.start, end: rollingWindow.end }
    : { range: rangeKey === '12m' ? ('custom' as const) : rangeKey };

  const summaryState = useApi<AnalysisSummary>(
    () => getAnalysisSummary({ ...rangeQuery, as_of: asOf, include_simulated: false }),
    [rangeKey, asOf],
  );
  const volumeState = useApi<AnalysisVolume>(
    () =>
      getAnalysisVolume({
        ...rangeQuery,
        group_by: period.groupBy,
        as_of: asOf,
        include_simulated: false,
      }),
    [rangeKey, period.groupBy, asOf],
  );
  // 心率区间分布与 Summary/Volume 共用同一 as_of 与周期，避免同一屏出现不同口径。
  const hrZonesState = useApi<AnalysisHrZones>(
    () => getAnalysisHrZones({ ...rangeQuery, as_of: asOf, include_simulated: false }),
    [rangeKey, asOf],
  );
  // 进阶视图：与主图共用同一周期与 as_of，避免同屏出现两种口径。
  const paceState = useApi<AnalysisPace>(
    () =>
      getAnalysisPace({
        ...rangeQuery,
        group_by: period.groupBy,
        as_of: asOf,
        include_simulated: false,
      }),
    [rangeKey, period.groupBy, asOf],
  );
  const hrState = useApi<AnalysisHr>(
    () =>
      getAnalysisHr({
        ...rangeQuery,
        group_by: period.groupBy,
        as_of: asOf,
        include_simulated: false,
      }),
    [rangeKey, period.groupBy, asOf],
  );
  const structureState = useApi<AnalysisStructure>(
    () => getAnalysisStructure({ ...rangeQuery, as_of: asOf, include_simulated: false }),
    [rangeKey, asOf],
  );

  // 页面自身已请求完整 Summary：关闭 useUserTimeZone 的额外 bootstrap GET，
  // 但继续复用它的共享快照与 UTC 回退语义。
  const sharedTimeZone = useUserTimeZone({ enabled: false });

  const summary = summaryState.loading || summaryState.error ? null : summaryState.data;
  const volume = volumeState.loading || volumeState.error ? null : volumeState.data;
  const sourceTimeZone = summaryState.data?.timezone ?? sharedTimeZone.timeZone;
  const timeZoneResolution = resolveTimeZone(sourceTimeZone);
  const timeZone = timeZoneResolution.timeZone;

  useEffect(() => {
    if (summaryState.data?.timezone) publishUserTimeZone(summaryState.data.timezone);
  }, [summaryState.data?.timezone]);

  const previousWindow = useMemo(
    () => (summary ? buildPreviousPeriodWindow(summary, rangeKey, timeZone) : null),
    [summary, rangeKey, timeZone],
  );

  const previousState = useApi<AnalysisSummary | null>(
    () =>
      previousWindow
        ? getAnalysisSummary({
            range: 'custom',
            start: previousWindow.start,
            end: previousWindow.end,
            as_of: asOf,
            include_simulated: false,
          })
        : Promise.resolve(null),
    [previousWindow?.start, previousWindow?.end, asOf],
  );

  const slots = useMemo(
    () => (volume ? buildAnalysisSlots(volume, period.groupBy, timeZone) : []),
    [volume, period.groupBy, timeZone],
  );

  const availability = useMemo<Record<AnalysisMetricKey, boolean>>(
    () => ({
      distance: metricAvailable(volume, 'distance'),
      count: metricAvailable(volume, 'count'),
      duration: metricAvailable(volume, 'duration'),
      pace: metricAvailable(volume, 'pace'),
      hr: metricAvailable(volume, 'hr'),
    }),
    [volume],
  );

  const reload = () => {
    summaryState.reload();
    volumeState.reload();
    hrZonesState.reload();
    previousState.reload();
    paceState.reload();
    hrState.reload();
    structureState.reload();
  };

  return (
    <div>
      <PageHeader
        title={t('analysisPage.trainingAnalysis')}
        description={t('analysisPage.periodSwitchingMetricSwitching')}
        actions={
          <div className="flex flex-wrap items-center justify-end gap-2">
            <PeriodSelector value={rangeKey} onChange={setRangeKey} />
            <TimeZoneBadge
              timeZone={timeZone}
              fallback={timeZoneResolution.fallback}
              loading={!summaryState.data && summaryState.loading}
              error={summaryState.error ?? (sharedTimeZone.status === 'error' ? sharedTimeZone.error : null)}
            />
          </div>
        }
      />

      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <MetricSelector value={metric} onChange={setMetric} availability={availability} />
        <p className="text-[11px] text-ink-muted">
          {t('analysisPage.periodBucketAs', { label: period.label, bucketLabel: period.bucketLabel, v3: ' ', v4: summary ? formatDateTimeInTimeZone(summary.as_of, timeZone) : '—' })}
        </p>
      </div>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,2fr)_minmax(280px,1fr)]">
        <AnalysisTrendCard
          metric={metric}
          summary={summary}
          volume={volume}
          slots={slots}
          groupBy={period.groupBy}
          loading={summaryState.loading}
          volumeLoading={volumeState.loading}
          summaryError={summaryState.error}
          volumeError={volumeState.error}
          available={availability[metric]}
          onRetry={reload}
        />

        <div className="space-y-4">
          <AnalysisSummaryPanel
            summary={summary}
            loading={summaryState.loading}
            error={summaryState.error}
            onRetry={summaryState.reload}
          />
          <AnalysisDefinitionCard
            metric={metric}
            summary={summary}
            volume={volume}
            available={availability[metric]}
          />
          <AnalysisHrZonesCard
            data={hrZonesState.loading || hrZonesState.error ? null : hrZonesState.data}
            loading={hrZonesState.loading}
            error={hrZonesState.error}
            onRetry={hrZonesState.reload}
          />
          <PeriodComparison
            current={summary}
            previous={previousState.data}
            previousWindow={previousWindow}
            loading={previousState.loading}
            error={previousState.error}
            onRetry={previousState.reload}
          />
        </div>
      </div>

      <div className="mt-4">
        <RollingTrendCard query={{ ...rangeQuery, as_of: asOf, include_simulated: false }} />
      </div>
      <div className="mt-4">
        <PaceHrCard key={rangeKey} query={{ ...rangeQuery, as_of: asOf, include_simulated: false }} />
      </div>

      <div className="mt-4">
        <TrainingCalendarCard query={{ ...rangeQuery, as_of: asOf, include_simulated: false }} />
      </div>

      <div className="mt-4">
        <DistanceDistributionCard key={rangeKey} query={{ ...rangeQuery, as_of: asOf, include_simulated: false }} />
      </div>

      <div className="mt-4">
        <PersonalBestCard asOf={asOf} />
      </div>

      <div className="mt-4">
        <PerformanceCard key={'performance-' + rangeKey} query={{ ...rangeQuery, as_of: asOf, include_simulated: false }} />
      </div>

      <div className="mt-4">
        <TrainingLoadCard key={rangeKey} query={{ ...rangeQuery, as_of: asOf, include_simulated: false }} />
      </div>

      <div className="mt-4">
        <ThresholdCard key={'threshold-' + rangeKey} query={{ ...rangeQuery, as_of: asOf, include_simulated: false }} />
      </div>

      <div className="mt-4">
        <RecoveryCard key={'recovery-' + rangeKey} query={{ ...rangeQuery, as_of: asOf }} />
      </div>

      <section className="mt-4">
        <h2 className="mb-2 text-subtitle font-semibold text-ink">{t('analysisPage.advancedViews')}</h2>
        <p className="mb-3 text-[11px] text-ink-muted">
          {t('analysisPage.threeCardsCome')} <span className="font-mono">/analysis/pace</span>{t('listSeparator.enumeration')}
          <span className="font-mono">/analysis/hr</span>{t('listSeparator.enumeration')}
          <span className="font-mono">/analysis/structure</span>{t('analysisPage.usingSamePeriodAs')}
        </p>
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
          <AnalysisPaceCard
            data={paceState.loading || paceState.error ? null : paceState.data}
            loading={paceState.loading}
            error={paceState.error}
            onRetry={paceState.reload}
          />
          <AnalysisHrCard
            data={hrState.loading || hrState.error ? null : hrState.data}
            loading={hrState.loading}
            error={hrState.error}
            onRetry={hrState.reload}
          />
          <AnalysisStructureCard
            data={structureState.loading || structureState.error ? null : structureState.data}
            loading={structureState.loading}
            error={structureState.error}
            onRetry={structureState.reload}
          />
        </div>
      </section>

      <p className="mt-4 rounded-panel border border-line bg-surface-sunken px-4 py-3 text-[11px] leading-relaxed text-ink-muted">
        {t('analysisPage.dataDefinitionCoreNumbers')} <span className="font-mono">/analysis/summary</span>{t('analysisPage.trendSeriesCome', { v1: ' ' })}
        <span className="font-mono">/analysis/volume</span>{t('analysisPage.detailsStructureCome', { v1: ' ' })}
        <span className="font-mono">/analysis/pace|hr|structure</span>{t('analysisPage.periodsWithoutBackendBucket', { v1: summary ? formatPeriodBounds(summary) : t('common.loading'), timeZone })}
      </p>
    </div>
  );
}
