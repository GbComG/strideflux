import { useState } from 'react';
import { useApi } from '../hooks/useApi';
import { useUserTimeZone } from '../hooks/useUserTimeZone';
import { listSources, listSyncJobs, listSyncLogs } from '../api/sources';
import type { SourceList, SyncJob, SyncJobList, SyncLogEvent } from '../api/sources';
import Card from '../components/Card';
import EmptyState from '../components/EmptyState';
import PageHeader from '../components/PageHeader';
import Skeleton from '../components/Skeleton';
import StatusBadge, { type BadgeVariant } from '../components/StatusBadge';
import { syncProblem } from './SourcesPage';
import TimeZoneBadge from '../components/TimeZoneBadge';
import { ApiError } from '../api/client';
import { EMPTY_VALUE, formatDateTimeInTimeZone } from '../lib/format';
import { useI18n } from '../i18n';

const LOG_LEVEL_VARIANT: Record<string, BadgeVariant> = {
  info: 'info',
  warning: 'warning',
  error: 'danger',
};

/** 同步记录：只读任务列表 + 任务事件日志按需展开；不触发同步，也不调用真实 Provider。 */
export default function SyncJobsPage() {
  const { t } = useI18n();
  const sourcesState = useApi<SourceList>(() => listSources(), []);
  const timeZoneState = useUserTimeZone();
  const timeZoneReady = timeZoneState.status !== 'loading';
  const sources = sourcesState.data?.items ?? [];
  const firstSource = sources[0] ?? null;
  const sourceNames = new Map(sources.map((source) => [source.id, source.name]));
  const sourceIds = sources.map((source) => source.id).join(',');

  // 聚合全部数据源的任务：并行拉取后按开始时间倒序（空值排末尾），前端只做展示排序，不改统计口径。
  const jobsState = useApi<SyncJobList>(
    () => {
      if (sources.length === 0) return Promise.resolve({ items: [], total: 0 });
      return Promise.all(sources.map((source) => listSyncJobs(source.id, 20))).then((results) => {
        const items = results.flatMap((result) => result.items);
        items.sort((a, b) => {
          const ta = a.started_at ? new Date(a.started_at).getTime() : 0;
          const tb = b.started_at ? new Date(b.started_at).getTime() : 0;
          return tb - ta;
        });
        return { items, total: results.reduce((acc, result) => acc + result.total, 0) };
      });
    },
    [sourceIds],
  );

  const [expandedJobId, setExpandedJobId] = useState<number | null>(null);
  const [logsByJob, setLogsByJob] = useState<Record<number, SyncLogEvent[]>>({});
  const [logsLoading, setLogsLoading] = useState<Record<number, boolean>>({});
  const [logsError, setLogsError] = useState<Record<number, string>>({});

  const fetchLogs = async (job: SyncJob) => {
    setLogsLoading((prev) => ({ ...prev, [job.id]: true }));
    setLogsError((prev) => ({ ...prev, [job.id]: '' }));
    try {
      const res = await listSyncLogs(job.data_source_id, job.id);
      setLogsByJob((prev) => ({ ...prev, [job.id]: res.items }));
    } catch (cause) {
      const apiError = ApiError.from(cause);
      setLogsError((prev) => ({
        ...prev,
        [job.id]: `${apiError.code} · ${apiError.message}`,
      }));
    } finally {
      setLogsLoading((prev) => ({ ...prev, [job.id]: false }));
    }
  };

  const toggleLogs = (job: SyncJob) => {
    if (expandedJobId === job.id) {
      setExpandedJobId(null);
      return;
    }
    setExpandedJobId(job.id);
    if (!logsByJob[job.id] && !logsError[job.id] && !logsLoading[job.id]) {
      void fetchLogs(job);
    }
  };

  return (
    <div>
      <PageHeader
        title={t('dataLayout.tabSyncJobs')}
        actions={
          <TimeZoneBadge
            timeZone={timeZoneState.timeZone}
            fallback={timeZoneState.fallback}
            loading={!timeZoneReady}
            error={timeZoneState.error}
          />
        }
      />

      {sourcesState.loading || jobsState.loading ? (
        <Card title={t('syncJobsPage.syncJobs')}>
          <Skeleton lines={5} />
        </Card>
      ) : sourcesState.error || jobsState.error ? (
        <Card title={t('syncJobsPage.syncJobs')}>
          <p className="text-caption text-danger">
            {sourcesState.error?.code ?? jobsState.error?.code} ·{' '}
            {sourcesState.error?.message ?? jobsState.error?.message}
          </p>
          <button
            type="button"
            onClick={() => {
              sourcesState.reload();
              jobsState.reload();
            }}
            className="mt-3 rounded-control border border-line-strong bg-surface px-3 py-1.5 text-caption text-ink"
          >
            {t('common.retry')}
          </button>
        </Card>
      ) : !firstSource ? (
        <Card title={t('syncJobsPage.syncJobs')}>
          <EmptyState
            title={t('sourceStatus.emptyTitle')}
            description={t('syncJobsPage.noSourcesMeansNo')}
            compact
          />
        </Card>
      ) : jobsState.data?.items.length === 0 ? (
        <Card title={t('syncJobsPage.syncJobsSources', { length: sources.length })}>
          <EmptyState title={t('syncJobsPage.noSyncJobsYet')} description={t('syncJobsPage.backendHasNoSync')} compact />
        </Card>
      ) : (
        <Card
          title={t('syncJobsPage.syncJobsSources', { length: sources.length })}
          description={t('syncJobsPage.jobsAllSourcesNewest')}
          padding="none"
        >
          <div className="overflow-x-auto">
            <table className="w-full min-w-[760px] text-body">
              <thead>
                <tr className="border-b border-line bg-surface-sunken text-caption text-ink-secondary">
                  <th scope="col" className="px-4 py-2.5 text-left font-medium">{t('syncJobsPage.job')}</th>
                  <th scope="col" className="px-4 py-2.5 text-left font-medium">{t('dataLayout.tabSources')}</th>
                  <th scope="col" className="px-4 py-2.5 text-left font-medium">{t('performanceCard.status')}</th>
                  <th scope="col" className="px-4 py-2.5 text-right font-medium">{t('syncJobsPage.read')}</th>
                  <th scope="col" className="px-4 py-2.5 text-right font-medium">{t('syncJobsPage.added')}</th>
                  <th scope="col" className="px-4 py-2.5 text-right font-medium">{t('syncSummary.jobStatus.skipped')}</th>
                  <th scope="col" className="px-4 py-2.5 text-right font-medium">{t('syncSummary.jobStatus.failed')}</th>
                  <th scope="col" className="px-4 py-2.5 text-left font-medium">{t('syncJobsPage.error')}</th>
                  <th scope="col" className="px-4 py-2.5 text-left font-medium">{t('recent.colTime')}</th>
                </tr>
              </thead>
              <tbody>
                {jobsState.data?.items.map((job) => {
                  const expanded = expandedJobId === job.id;
                  const events = logsByJob[job.id] ?? [];
                  const loading = Boolean(logsLoading[job.id]);
                  const error = logsError[job.id];
                  return (
                    <LogsRowGroup
                      key={job.id}
                      job={job}
                      expanded={expanded}
                      sourceName={sourceNames.get(job.data_source_id) ?? `#${job.data_source_id}`}
                      timeZoneReady={timeZoneReady}
                      timeZone={timeZoneState.timeZone}
                      events={events}
                      loading={loading}
                      error={error}
                      onToggle={() => toggleLogs(job)}
                      onRetry={() => void fetchLogs(job)}
                    />
                  );
                })}
              </tbody>
            </table>
          </div>
        </Card>
      )}
    </div>
  );
}

interface LogsRowGroupProps {
  job: SyncJob;
  expanded: boolean;
  sourceName: string;
  timeZoneReady: boolean;
  timeZone: string;
  events: SyncLogEvent[];
  loading: boolean;
  error: string;
  onToggle: () => void;
  onRetry: () => void;
}

function LogsRowGroup({
  job,
  expanded,
  sourceName,
  timeZoneReady,
  timeZone,
  events,
  loading,
  error,
  onToggle,
  onRetry,
}: LogsRowGroupProps) {
  const { t } = useI18n();
  const health = job.health;
  const statusKeys: Record<string, 'succeeded' | 'partial' | 'failed' | 'running' | 'pending'> = {
    succeeded: 'succeeded', partial: 'partial', failed: 'failed', running: 'running', pending: 'pending',
  };
  const statusText = job.approval_required ? t('syncApproval.states.APPROVAL_REQUIRED')
    : job.status === 'cancelled' ? t('syncApproval.states.CANCELLED')
    : statusKeys[job.status] ? t(`syncSummary.jobStatus.${statusKeys[job.status]}`) : job.status;
  return (
    <>
      <tr className="border-b border-line/70 last:border-b-0">
        <td className="px-4 py-3">
          <button
            type="button"
            onClick={onToggle}
            aria-expanded={expanded}
            className="font-mono text-[12px] text-accent hover:underline"
          >
            {expanded ? '▾' : '▸'} #{job.id}
          </button>
          {job.scope === 'health' ? <span className="ml-2 text-caption text-ink-muted">{t('sourceStatus.syncHealth')}</span> : null}
        </td>
        <td className="px-4 py-3 text-caption text-ink-secondary">{sourceName}</td>
        <td className="px-4 py-3 text-caption text-ink-secondary">{statusText}</td>
        <td className="px-4 py-3 text-right tabular text-ink">{health ? health.created + health.updated + health.duplicate + health.rejected : job.fetched}</td>
        <td className="px-4 py-3 text-right tabular text-ink">{health?.created ?? job.created}</td>
        <td className="px-4 py-3 text-right tabular text-ink">{health?.duplicate ?? job.skipped_duplicate + job.skipped_invalid}</td>
        <td className="px-4 py-3 text-right tabular text-ink">{health?.rejected ?? job.failed_records}</td>
        <td
          className={`max-w-[220px] truncate px-4 py-3 text-caption ${
            job.error_message ?? job.error_code ? 'text-danger' : 'text-ink-secondary'
          }`}
        >
          {job.error_code || job.error_message ? (job.status === 'partial'
            ? t('sourcesPage.partial') : syncProblem(job.error_code)) : '—'}
        </td>
        <td className="px-4 py-3 text-caption text-ink-secondary">
          {timeZoneReady ? formatDateTimeInTimeZone(job.started_at, timeZone) : EMPTY_VALUE}
        </td>
      </tr>
      {expanded ? (
        <tr className="border-b border-line/70 last:border-b-0">
          <td colSpan={9} className="bg-surface-sunken px-4 py-3">
            {(job.error_message || job.error_code) && (
              <p className="mb-3 break-words text-caption">{[job.error_code, job.error_message].filter(Boolean).join(' · ')}</p>
            )}
            {loading ? (
              <Skeleton lines={2} />
            ) : error ? (
              <p className="flex flex-wrap items-center gap-3 text-caption text-danger">
                <span>{error}</span>
                <button
                  type="button"
                  onClick={onRetry}
                  className="rounded-control border border-line-strong bg-surface px-2 py-1 text-[11px] text-ink"
                >
                  {t('common.retry')}
                </button>
              </p>
            ) : events.length === 0 ? (
              <p className="text-caption text-ink-muted">{t('syncJobsPage.noEventLogJob')}</p>
            ) : (
              <ul className="space-y-2">
                {events.map((event) => (
                  <li key={event.id} className="flex flex-wrap items-center gap-2 text-caption">
                    <StatusBadge variant={LOG_LEVEL_VARIANT[event.level] ?? 'neutral'}>
                      {event.level}
                    </StatusBadge>
                    <span className="font-mono text-[11px] text-ink-secondary">{event.event_type}</span>
                    {event.code ? <span className="font-mono text-[11px] text-ink-muted">{event.code}</span> : null}
                    <span className="min-w-0 flex-1 break-words text-ink">
                      {event.message ?? EMPTY_VALUE}
                    </span>
                    <span className="text-[11px] text-ink-muted">
                      {timeZoneReady ? formatDateTimeInTimeZone(event.created_at, timeZone) : EMPTY_VALUE}
                    </span>
                    {event.approval && (
                      <pre className="basis-full whitespace-pre-wrap break-all text-caption text-ink-secondary">
                        {JSON.stringify(event.approval, null, 2)}
                      </pre>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </td>
        </tr>
      ) : null}
    </>
  );
}
