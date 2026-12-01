import { useState } from 'react';
import { useApi } from '../hooks/useApi';
import { useUserTimeZone } from '../hooks/useUserTimeZone';
import { listSources, triggerSync } from '../api/sources';
import type { SourceList, SyncJob } from '../api/sources';
import { ApiError } from '../api/client';
import type { DataSource } from '../api/types';
import PageHeader from '../components/PageHeader';
import SourceStatusList from '../components/SourceStatusList';
import type { SourceSyncState } from '../components/SourceStatusList';
import TrainingSyncSummary from '../components/TrainingSyncSummary';
import StatusBadge from '../components/StatusBadge';
import TimeZoneBadge from '../components/TimeZoneBadge';
import CapabilityBundleCard from '../features/sources/CapabilityBundleCard';
import GarminSidecarCard from '../features/sources/GarminSidecarCard';
import CorosAuthorizationCard from '../features/sources/CorosAuthorizationCard';
import CorosNetworkSettings from '../features/sources/CorosNetworkSettings';
import SyncApprovalCard from '../features/sources/SyncApprovalCard';
import { DISABLED_CAPABILITIES } from '../api/capabilities';
import { translate, useI18n, type MessageKey } from '../i18n';

/** 501 能力的说明文案：按 method + path 映射到本地化文案；未登记的保持 api 层原文。 */
const CAPABILITY_REASON_KEYS: Record<string, MessageKey> = {
  'PATCH /sources/{id}': 'sourcesPage.capabilityReasons.patchSource',
  'DELETE /sources/{id}': 'sourcesPage.capabilityReasons.deleteSource',
};

function conflictReason(error: ApiError): string | null {
  if (typeof error.detail !== 'object' || error.detail === null) return null;
  const reason = (error.detail as Record<string, unknown>).reason;
  return reason === 'running_job_conflict' ? translate('sourcesPage.conflict') : null;
}

function syncFailureLabel(error: ApiError): string {
  const conflict = conflictReason(error);
  if (conflict) return translate('sourcesPage.conflictRetry', { reason: conflict });
  return `${error.code} · ${error.message}`;
}

function jobSuccessLabel(job: SyncJob): string {
  if (job.scope === 'health') {
    const stats = job.health;
    return translate('sourcesPage.healthDone', {
      id: job.id, created: stats?.created ?? 0, updated: stats?.updated ?? 0, duplicate: stats?.duplicate ?? 0,
    });
  }
  const base = translate('sourcesPage.jobDone', { id: job.id, created: job.created, updated: job.updated });
  const metrics = job.training_metrics;
  if (!metrics) return translate('sourcesPage.metricsNotRun', { base });
  if (metrics.status === 'succeeded') {
    return translate('sourcesPage.metricsSucceeded', {
      base,
      created: metrics.created ?? 0,
      days: metrics.days_with_data ?? 0,
    });
  }
  return translate('sourcesPage.metricsOther', {
    base,
    status: metrics.status,
    code: metrics.error_code ? translate('sourcesPage.metricsCode', { code: metrics.error_code }) : '',
  });
}

function jobState(job: SyncJob): SourceSyncState {
  if (job.status === 'succeeded') {
    return { status: 'success', jobId: job.id, label: jobSuccessLabel(job) };
  }
  if (job.status === 'partial') {
    const healthIssues = Object.entries(job.health?.issues ?? {}).map(([tool, code]) => `${tool} ${code}`);
    const codes = new Set([job.error_code, ...healthIssues, ...(job.events ?? [])
      .filter((event) => event.level === 'warning' || event.level === 'error')
      .map((event) => event.code)].filter(Boolean));
    return { status: 'partial', jobId: job.id, label: translate('sourcesPage.partial') + ' ' + jobSuccessLabel(job),
      diagnostic: [...codes].join(' · ') };
  }
  const healthIssues = Object.entries(job.health?.issues ?? {}).map(([tool, code]) => `${tool} ${code}`);
  const detail = [job.error_code, job.error_message, ...healthIssues].filter(Boolean).join(' · ')
    || translate('sourcesPage.unknownError');
  const label = syncProblem(job.error_code);
  const dispatched = job.mcp_dispatched_reads ?? 0;
  return {
    status: job.status === 'cancelled' ? 'cancelled' : 'failed',
    label: job.status === 'cancelled' && dispatched > 0
      ? label + ' ' + translate('sourcesPage.dispatchedReads', { count: dispatched })
      : label,
    diagnostic: detail,
  };
}

export function syncProblem(code?: string | null): string {
  if (code === 'OWNER_APPROVAL_TIMEOUT') return translate('sourcesPage.approvalTimedOut');
  if (code === 'OWNER_APPROVAL_REJECTED' || code === 'OWNER_APPROVAL_CANCELLED') {
    return translate('sourcesPage.approvalCancelled');
  }
  if (code === 'OWNER_APPROVAL_REQUIRED') return translate('sourcesPage.approvalMissing');
  if (code === 'TRANSPORT_ERROR' || code === 'GARMIN_SIDECAR_NOT_READY') return translate('sourcesPage.connectionLost');
  if (code === 'MCP_APPROVAL_INTERRUPTED') return translate('sourcesPage.approvalInterrupted');
  return translate('sourcesPage.syncFailed');
}

/** 数据源页：Garmin 本机服务 → 来源状态与手动同步 → 同步结果 → 501 说明。 */
export default function SourcesPage() {
  const { t } = useI18n();
  const { data, error, loading, reload } = useApi<SourceList>(() => listSources(), []);
  const timeZoneState = useUserTimeZone();
  const timeZoneReady = timeZoneState.status !== 'loading';
  const sourceCapabilities = DISABLED_CAPABILITIES.filter((item) => item.path.startsWith('/sources'));
  const [syncStates, setSyncStates] = useState<Record<string, SourceSyncState>>({});
  const [summaryRefreshKey, setSummaryRefreshKey] = useState(0);
  const [flows, setFlows] = useState<Record<number, string>>({});

  const handleSync = async (source: DataSource, scope?: 'health') => {
    if (flows[source.id]) return;
    const flowId = crypto.randomUUID();
    setFlows((previous) => ({ ...previous, [source.id]: flowId }));
    setSyncStates((previous) => ({
      ...previous,
      [String(source.id)]: { status: 'syncing' },
    }));

    try {
      const job = await triggerSync(source.id, { scope, approvalFlowId: flowId, timeoutMs: 30 * 60_000 });
      setSyncStates((previous) => ({
        ...previous,
        [String(source.id)]: jobState(job),
      }));
      setSummaryRefreshKey((value) => value + 1);
      reload();
    } catch (cause: unknown) {
      const apiError = ApiError.from(cause);
      setSyncStates((previous) => ({
        ...previous,
        [String(source.id)]: { status: 'failed', label: conflictReason(apiError) ?? syncProblem(apiError.code),
          diagnostic: syncFailureLabel(apiError) },
      }));
    } finally {
      setFlows((previous) => {
        const next = { ...previous };
        delete next[source.id];
        return next;
      });
    }
  };

  return (
    <div>
      <PageHeader
        eyebrow={t('dataLayout.eyebrow')}
        title={t('sourcesPage.title')}
        description={t('sourcesPage.description')}
        actions={
          <TimeZoneBadge
            timeZone={timeZoneState.timeZone}
            fallback={timeZoneState.fallback}
            loading={!timeZoneReady}
            error={timeZoneState.error}
          />
        }
      />

      <div className="grid gap-5 xl:grid-cols-[minmax(0,1.5fr)_minmax(320px,1fr)] xl:items-start">
        <div className="min-w-0 space-y-5">
          <CapabilityBundleCard />
          <CorosAuthorizationCard onChanged={reload} />
          <CorosNetworkSettings />
          {Object.entries(flows).map(([sourceId, flowId]) => (
            <SyncApprovalCard key={flowId} sourceId={Number(sourceId)} flowId={flowId}
              sourceName={data?.items.find((source) => source.id === Number(sourceId))?.name} />
          ))}

          <SourceStatusList
            sources={data?.items ?? []}
            loading={loading}
            error={error}
            timeZone={timeZoneState.timeZone}
            timeZoneReady={timeZoneReady}
            onRetry={reload}
            onSync={handleSync}
            onSyncHealth={(source) => void handleSync(source, 'health')}
            syncStates={syncStates}
          />

          <TrainingSyncSummary
            sources={data?.items ?? []}
            sourcesLoading={loading}
            sourcesError={error}
            timeZone={timeZoneState.timeZone}
            timeZoneReady={timeZoneReady}
            onRetry={reload}
            refreshKey={summaryRefreshKey}
          />
        </div>

        <div className="min-w-0 space-y-5">
          <GarminSidecarCard
            externalSource={data?.items.find((source) => source.source_type === 'garmin_mcp' && source.implementation !== 'runnerdata_garmin_sidecar')}
            registered={data?.items.some((source) => source.implementation === 'runnerdata_garmin_sidecar') ?? false}
            onRegistered={reload}
          />

          <details className="rounded-panel border border-line bg-surface px-4 py-3 text-caption">
            <summary className="cursor-pointer font-medium">{t('sourcesPage.diagnostics')}</summary>
            <ul className="mt-3 space-y-2 text-ink-secondary">
              {sourceCapabilities.map((item) => {
                const reasonKey = CAPABILITY_REASON_KEYS[`${item.method} ${item.path}`];
                return (
                  <li key={`${item.method}-${item.path}`} className="space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="w-16 shrink-0 font-mono text-[11px] font-semibold text-ink-muted">{item.method}</span>
                      <span className="min-w-0 flex-1 font-mono text-[11px] text-ink">{item.path}</span>
                      <StatusBadge variant="neutral">{t('sourcesPage.unimplementedBadge')}</StatusBadge>
                    </div>
                    <p className="pl-[4.5rem] text-[11px] text-ink-muted">{reasonKey ? t(reasonKey) : item.reason}</p>
                  </li>
                );
              })}
            </ul>
          </details>
        </div>
      </div>
    </div>
  );
}
