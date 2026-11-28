import type { ReactNode } from 'react';
import type { ApiError } from '../api/client';
import type { AnalysisSummary } from '../api/types';
import type { WeekSlot } from '../lib/week';
import { formatDateTimeInTimeZone, formatDistanceMeters, formatTimeZoneLabel, resolveTimeZone } from '../lib/format';
import { useI18n } from '../i18n';
import EmptyState from './EmptyState';
import ErrorPanel from './ErrorPanel';
import PeriodBadge from './PeriodBadge';
import Skeleton from './Skeleton';
import WeekBarChart from './WeekBarChart';

export interface MetricHeroCardProps {
  summary: AnalysisSummary | null;
  slots: WeekSlot[];
  loading: boolean;
  error: ApiError | null;
  onRetry: () => void;
  /** 主数字右侧的指标栏（训练次数、时长、配速等），由页面传入 */
  rail?: ReactNode;
}

/**
 * 本周跑量主面板：品牌主视觉。
 * 大号跑量数字 + 七日槽位图 + 可选指标栏；无活动时绝不显示 0 km 大数字。
 */
export default function MetricHeroCard({ summary, slots, loading, error, onRetry, rail }: MetricHeroCardProps) {
  const { t } = useI18n();
  const noActivities = summary?.activity_count === 0;
  const timeZoneInfo = resolveTimeZone(summary?.timezone);

  let body: ReactNode;
  if (loading) {
    body = <Skeleton lines={6} />;
  } else if (error) {
    body = <ErrorPanel title={t('hero.loadFailed')} error={error} onRetry={onRetry} />;
  } else if (noActivities) {
    body = (
      <EmptyState
        title={t('hero.emptyTitle')}
        description={t('hero.emptyDescription')}
        hint={t('hero.emptyHint')}
        compact
      />
    );
  } else if (summary) {
    body = (
      <div className="grid gap-8 xl:grid-cols-[minmax(0,0.9fr)_minmax(460px,1.1fr)] xl:items-end">
        <div className="min-w-0">
          <div className="flex items-baseline gap-3">
            <span className="rd-figure text-metric-hero text-ink">{formatDistanceMeters(summary.total_distance_m)}</span>
            <span className="text-title font-medium text-ink-muted">km</span>
          </div>
          <div className="mt-3 h-[3px] w-14 rounded-full bg-accent" aria-hidden="true" />
          <p className="mt-4 text-caption text-ink-secondary">
            {formatDateTimeInTimeZone(summary.as_of, timeZoneInfo.timeZone)} · {formatTimeZoneLabel(timeZoneInfo)}
          </p>
          <p className="mt-1 text-caption text-ink-muted">
            {t('hero.countLine', { count: summary.activity_count, version: summary.algorithm_version })}
          </p>
        </div>
        <WeekBarChart slots={slots} />
      </div>
    );
  } else {
    body = <Skeleton lines={4} />;
  }

  return (
    <section className="rd-card overflow-hidden">
      <div className="p-6 md:p-8">
        <header className="mb-6 flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 className="rd-eyebrow">{t('hero.title')}</h2>
            <p className="mt-1.5 max-w-xl text-caption text-ink-muted">{t('hero.description')}</p>
          </div>
          {summary ? <PeriodBadge partial={summary.partial_period} /> : null}
        </header>
        {body}
      </div>
      {rail ? <div className="border-t border-line bg-surface-sunken/60 px-6 py-5 md:px-8">{rail}</div> : null}
    </section>
  );
}
