import { useMemo } from 'react';
import type { SourceList, SyncJob } from '../api/sources';
import { listSyncJobs } from '../api/sources';
import { useApi } from '../hooks/useApi';
import Card from './Card';
import EmptyState from './EmptyState';
import Skeleton from './Skeleton';
import StatusBadge, { type BadgeVariant } from './StatusBadge';
import { formatDateTimeInTimeZone } from '../lib/format';
import ErrorPanel from './ErrorPanel';
import { useI18n, type MessageKey, type TFunction } from '../i18n';

interface Props {
  sources: SourceList['items'];
  sourcesLoading: boolean;
  sourcesError: { code: string; message: string } | null;
  timeZone: string;
  timeZoneReady: boolean;
  onRetry: () => void;
  /** 手动同步完成后递增，触发本卡重新读取最近任务。 */
  refreshKey?: number;
}

const STATUS_VARIANT: Record<string, BadgeVariant> = {
  succeeded: 'success',
  partial: 'warning',
  failed: 'danger',
  running: 'info',
  pending: 'info',
  skipped: 'neutral',
};

const STATUS_LABEL_KEYS: Record<string, MessageKey> = {
  succeeded: 'syncSummary.jobStatus.succeeded',
  partial: 'syncSummary.jobStatus.partial',
  failed: 'syncSummary.jobStatus.failed',
  running: 'syncSummary.jobStatus.running',
  pending: 'syncSummary.jobStatus.pending',
  skipped: 'syncSummary.jobStatus.skipped',
  cancelled: 'syncApproval.states.CANCELLED',
};

function activityLine(job: SyncJob, t: TFunction) {
  return t('syncSummary.activityLine', {
    fetched: job.fetched,
    created: job.created,
    updated: job.updated,
    skipped: job.skipped_duplicate + job.skipped_invalid,
    failed: job.failed_records,
  });
}

function trainingLine(job: SyncJob, t: TFunction): string {
  const metrics = job.training_metrics;
  if (!metrics) {
    if (job.status === 'running' || job.status === 'pending') return t('syncSummary.trainingWaiting');
    return t('syncSummary.trainingNotRun');
  }
  const parts = [
    t('syncSummary.trainingStatus', { status: metrics.status }),
    t('syncSummary.trainingWindow', { start: metrics.start_date ?? '—', end: metrics.end_date ?? '—' }),
    t('syncSummary.trainingDays', { days: metrics.days_with_data ?? metrics.fetched_days ?? '—' }),
    t('syncSummary.trainingCreated', { value: metrics.created ?? '—' }),
    t('syncSummary.trainingUpdated', { value: metrics.updated ?? '—' }),
    t('syncSummary.trainingSkipped', { value: (metrics.duplicate ?? 0) + (metrics.rejected ?? 0) }),
  ];
  const reason = metrics.error_message ?? metrics.error_code ?? metrics.reason;
  return reason ? `${parts.join(' · ')} · ${t('syncSummary.trainingReason', { reason })}` : parts.join(' · ');
}

/** 数据源页的最近任务：同时展示活动同步结果与 T10 训练指标子任务。 */
export default function TrainingSyncSummary({
  sources,
  sourcesLoading,
  sourcesError,
  timeZone,
  timeZoneReady,
  onRetry,
  refreshKey = 0,
}: Props) {
  const { t } = useI18n();
  const garminSources = sources.filter((source) => source.source_type === 'garmin_mcp');
  const ids = garminSources.map((source) => source.id).join(',');

  const jobsState = useApi<SyncJob[]>(
    () => {
      if (garminSources.length === 0) return Promise.resolve([]);
      return Promise.all(
        garminSources.map((source) => listSyncJobs(source.id, 5)),
      ).then((results) => {
        const jobs = results.flatMap((result) => result.items);
        jobs.sort((a, b) => {
          const ta = a.started_at ? new Date(a.started_at).getTime() : 0;
          const tb = b.started_at ? new Date(b.started_at).getTime() : 0;
          return tb - ta;
        });
        return jobs.slice(0, 10);
      });
    },
    [ids, refreshKey],
  );

  const sourceNames = useMemo(
    () => new Map(garminSources.map((source) => [source.id, source.name])),
    [garminSources],
  );

  if (sourcesLoading) {
    return (
      <Card title={t('syncSummary.title')}>
        <Skeleton lines={3} />
      </Card>
    );
  }

  if (sourcesError) {
    return (
      <Card title={t('syncSummary.title')}>
        <p className="text-caption text-danger" role="alert">
          {sourcesError.code} · {sourcesError.message}
        </p>
        <button type="button" onClick={onRetry} className="rd-btn rd-btn-secondary mt-3">
          {t('common.retry')}
        </button>
      </Card>
    );
  }

  if (garminSources.length === 0) {
    return (
      <Card title={t('syncSummary.title')}>
        <EmptyState title={t('syncSummary.noGarminTitle')} description={t('syncSummary.noGarminDescription')} compact />
      </Card>
    );
  }

  return (
    <Card
      title={t('syncSummary.title')}
      description={t('syncSummary.description')}
      padding="md"
    >
      {jobsState.loading ? (
        <Skeleton lines={3} />
      ) : jobsState.error ? (
        <ErrorPanel title={t('syncSummary.loadFailed')} error={jobsState.error} onRetry={jobsState.reload} showRequestId={false} />
      ) : (jobsState.data?.length ?? 0) === 0 ? (
        <EmptyState
          title={t('syncSummary.emptyTitle')}
          description={t('syncSummary.emptyDescription')}
          compact
        />
      ) : (
        <ul className="divide-y divide-line overflow-hidden rounded-panel border border-line">
          {jobsState.data?.map((job) => (
            <li key={job.id} className="bg-surface-sunken/50 px-4 py-3">
              <div className="flex flex-wrap items-center gap-2 text-caption">
                <span className="font-mono text-[11px] text-ink-muted">#{job.id}</span>
                <span className="font-medium text-ink">
                  {sourceNames.get(job.data_source_id) ?? `#${job.data_source_id}`}
                </span>
                <StatusBadge variant={STATUS_VARIANT[job.status] ?? 'neutral'}>
                  {job.approval_required ? t('syncApproval.states.APPROVAL_REQUIRED')
                    : STATUS_LABEL_KEYS[job.status] ? t(STATUS_LABEL_KEYS[job.status]) : job.status}
                </StatusBadge>
                <span className="ml-auto text-[11px] text-ink-muted">
                  {timeZoneReady ? formatDateTimeInTimeZone(job.finished_at ?? job.started_at, timeZone) : '—'}
                </span>
              </div>
              {job.scope === 'health' ? (
                <p className="mt-1 text-caption text-ink-secondary">{t('sourcesPage.healthDone', {
                  id: job.id, created: job.health?.created ?? 0,
                  updated: job.health?.updated ?? 0, duplicate: job.health?.duplicate ?? 0,
                })}</p>
              ) : (
                <>
                  <p className="mt-1 text-caption text-ink-secondary">{activityLine(job, t)}</p>
                  <details className="mt-2 text-caption text-ink-secondary">
                    <summary className="cursor-pointer">{t('syncSummary.trainingDetails')}</summary>
                    <p className="mt-1">{trainingLine(job, t)}</p>
                  </details>
                </>
              )}
              {job.error_message || job.error_code ? (
                <details className="mt-2 text-caption text-danger">
                  <summary className="cursor-pointer">{t('sourcesPage.diagnostics')}</summary>
                  <p className="mt-1">{t('syncSummary.overallError', { value: job.error_message ?? job.error_code })}</p>
                </details>
              ) : null}
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
