import { useEffect, useMemo, useState } from 'react';
import PageHeader from '../components/PageHeader';
import StatusBadge from '../components/StatusBadge';
import PeriodBadge from '../components/PeriodBadge';
import MetricHeroCard from '../components/MetricHeroCard';
import TrainingMetricsPanel from '../components/TrainingMetricsPanel';
import HrCoverageCard from '../components/HrCoverageCard';
import RecentActivityList from '../components/RecentActivityList';
import SourceStatusList from '../components/SourceStatusList';
import StatCard from '../components/StatCard';
import TimeZoneBadge from '../components/TimeZoneBadge';
import { useApi } from '../hooks/useApi';
import { getAnalysisSummary, getAnalysisVolume } from '../api/analysis';
import { listActivities } from '../api/activities';
import { listSources } from '../api/sources';
import type { AnalysisSummary, AnalysisVolume, ActivityPage } from '../api/types';
import type { SourceList } from '../api/sources';
import { buildWeekSlots } from '../lib/week';
import { publishUserTimeZone } from '../hooks/useUserTimeZone';
import { useI18n } from '../i18n';
import {
  formatDuration,
  formatHeartRate,
  formatPace,
  formatDateTimeInTimeZone,
  formatTimeZoneLabel,
  resolveTimeZone,
} from '../lib/format';

/**
 * 概览：一个主结论（本周跑量）+ 指标栏 → 近期训练 → 训练负荷 → 数据与同步。
 * 七日柱图只做本地日期槽位映射；数值完全来自 volume.buckets。
 */
export default function DashboardPage() {
  const { t, locale } = useI18n();
  const [asOf] = useState(() => new Date().toISOString());

  const summaryState = useApi<AnalysisSummary>(
    () => getAnalysisSummary({ range: 'week', as_of: asOf }),
    [asOf],
  );
  const volumeState = useApi<AnalysisVolume>(
    () => getAnalysisVolume({ range: 'week', group_by: 'day', as_of: asOf }),
    [asOf],
  );
  const activitiesState = useApi<ActivityPage>(
    () => listActivities({ page: 1, page_size: 5 }),
    [],
  );
  const sourcesState = useApi<SourceList>(() => listSources(), []);

  const summary = summaryState.data;
  const volume = volumeState.data;
  const timeZoneInfo = resolveTimeZone(summary?.timezone);
  const timeZone = timeZoneInfo.timeZone;
  const timeZoneReady = Boolean(summary) || Boolean(summaryState.error);

  // Dashboard 已请求 Summary：把同一 timezone 写入共享缓存，其他页面直接复用，不重复请求。
  useEffect(() => {
    if (summary?.timezone) publishUserTimeZone(summary.timezone);
  }, [summary?.timezone]);

  // 槽位的星期文案随语言变化：locale 作为依赖重建（不重新请求数据）。
  const slots = useMemo(() => {
    if (!summary || !volume) return [];
    return buildWeekSlots(
      summary.range_start_local,
      summary.as_of_local,
      summary.timezone,
      volume.buckets,
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [summary, volume, locale]);

  const periodLabel = summary
    ? `${formatDateTimeInTimeZone(summary.as_of, timeZone)} · ${formatTimeZoneLabel(timeZoneInfo)}`
    : t('dashboard.loadingWeek');

  const rail = (
    <div className="grid grid-cols-2 gap-x-6 gap-y-5 lg:grid-cols-4 lg:divide-x lg:divide-line [&>*]:lg:pl-6 [&>*:first-child]:lg:pl-0">
      <StatCard
        variant="inline"
        label={t('dashboard.sessions')}
        value={summary ? summary.activity_count : null}
        unit={t('common.units.times')}
        hint={
          summary
            ? t('dashboard.sessionsHint', {
                sample: summary.sample_size,
                simulated: summary.includes_simulated ? t('dashboard.simulatedIncluded') : t('dashboard.simulatedExcluded'),
              })
            : summaryState.error?.code
        }
      />
      <StatCard
        variant="inline"
        label={t('dashboard.duration')}
        value={summary ? formatDuration(summary.total_duration_s) : null}
        hint={summary ? t('dashboard.durationHint') : summaryState.error?.code}
      />
      <StatCard
        variant="inline"
        label={t('dashboard.weightedPace')}
        value={summary ? formatPace(summary.avg_pace_s_per_km) : null}
        unit="/km"
        hint={
          summary
            ? t('dashboard.weightedPaceHint', { method: summary.avg_pace_method, count: summary.pace_valid_count })
            : summaryState.error?.code
        }
      />
      <StatCard
        variant="inline"
        label={t('dashboard.avgHr')}
        value={summary && summary.hr_coverage !== null && summary.hr_coverage > 0 ? formatHeartRate(summary.avg_hr_exact ?? summary.avg_hr) : null}
        unit="bpm"
        hint={summary ? t('hrCoverage.description') : summaryState.error?.code}
      />
    </div>
  );

  return (
    <div>
      <PageHeader
        eyebrow={t('dashboard.eyebrow')}
        title={t('dashboard.title')}
        description={t('dashboard.description')}
        badge={summary ? <PeriodBadge partial={summary.partial_period} /> : <StatusBadge variant="neutral">{t('common.loading')}</StatusBadge>}
        actions={
          <TimeZoneBadge
            timeZone={timeZone}
            fallback={timeZoneInfo.fallback}
            loading={!summary && !summaryState.error}
            error={summaryState.error}
          />
        }
      />

      <div className="space-y-10">
        <section className="space-y-3">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-caption text-ink-muted tabular">
            <span>{t('dashboard.weekLine', { period: periodLabel })}</span>
            <span aria-hidden="true">·</span>
            <span>
              {t('dashboard.rangeLine', {
                range: summary ? `${summary.range_start_local.slice(0, 10)}–${summary.as_of_local.slice(0, 10)}` : '—',
              })}
            </span>
            {summary ? (
              <>
                <span aria-hidden="true">·</span>
                <span>{t('dashboard.algorithmLine', { version: summary.algorithm_version })}</span>
              </>
            ) : null}
          </div>

          <MetricHeroCard
            summary={summary}
            slots={slots}
            loading={summaryState.loading || volumeState.loading}
            error={summaryState.error ?? volumeState.error}
            onRetry={() => {
              summaryState.reload();
              volumeState.reload();
            }}
            rail={rail}
          />
        </section>

        <section className="space-y-4" aria-labelledby="dashboard-recent">
          <h2 id="dashboard-recent" className="rd-eyebrow">{t('dashboard.sectionRecent')}</h2>
          <div className="grid grid-cols-1 gap-5 xl:grid-cols-[minmax(0,1.55fr)_minmax(320px,1fr)]">
            <RecentActivityList
              activities={activitiesState.data?.items ?? []}
              loading={activitiesState.loading}
              error={activitiesState.error}
              timeZone={timeZone}
              timeZoneReady={timeZoneReady}
              onRetry={activitiesState.reload}
            />
            <HrCoverageCard
              summary={summary}
              loading={summaryState.loading}
              error={summaryState.error}
              onRetry={summaryState.reload}
            />
          </div>
        </section>

        <TrainingMetricsPanel
          timeZone={timeZone}
          timeZoneReady={timeZoneReady}
          endDate={summary?.as_of_local.slice(0, 10)}
        />

        <section className="space-y-4" aria-labelledby="dashboard-system">
          <h2 id="dashboard-system" className="rd-eyebrow">{t('dashboard.sectionSystem')}</h2>
          <SourceStatusList
            sources={sourcesState.data?.items ?? []}
            loading={sourcesState.loading}
            error={sourcesState.error}
            timeZone={timeZone}
            timeZoneReady={timeZoneReady}
            onRetry={sourcesState.reload}
          />
        </section>

        <div className="space-y-1.5 border-t border-line pt-5 text-[11px] leading-relaxed text-ink-muted">
          <p>
            {t('dashboard.footnote1', { summary: '/analysis/summary', volume: '/analysis/volume' })}
          </p>
          <p>
            {t('dashboard.footnote2', {
              sources: '/sources',
              hr: summary ? formatHeartRate(summary.avg_hr_exact ?? summary.avg_hr) : '—',
            })}
          </p>
        </div>
      </div>
    </div>
  );
}
