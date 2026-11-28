import type { ApiError } from '../api/client';
import type { DataSource, DataSourceStatus } from '../api/types';
import { EMPTY_VALUE, formatDateTimeInTimeZone, formatSource } from '../lib/format';
import Card from './Card';
import EmptyState from './EmptyState';
import Skeleton from './Skeleton';
import ErrorPanel from './ErrorPanel';
import StatusBadge, { type BadgeVariant } from './StatusBadge';
import { translate, useI18n } from '../i18n';
import type { MessageKey } from '../i18n';

interface StatusMeta {
  /** 当前语言下的状态文案（读取时解析，随语言切换） */
  readonly label: string;
  labelKey: MessageKey;
  variant: BadgeVariant;
}

function meta(labelKey: MessageKey, variant: BadgeVariant): StatusMeta {
  return {
    labelKey,
    variant,
    get label() {
      return translate(labelKey);
    },
  };
}

/** 后端 8 种 DataSourceStatus 全部覆盖；不得遗漏 reauthorization_required。 */
export const SOURCE_STATUS_META: Record<DataSourceStatus, StatusMeta> = {
  unconfigured: meta('sourceStatus.status.unconfigured', 'neutral'),
  configured: meta('sourceStatus.status.configured', 'info'),
  connecting: meta('sourceStatus.status.connecting', 'warning'),
  connected: meta('sourceStatus.status.connected', 'success'),
  syncing: meta('sourceStatus.status.syncing', 'info'),
  sync_failed: meta('sourceStatus.status.sync_failed', 'danger'),
  reauthorization_required: meta('sourceStatus.status.reauthorization_required', 'warning'),
  disabled: meta('sourceStatus.status.disabled', 'neutral'),
};

export interface SourceStatusListProps {
  sources: DataSource[];
  loading: boolean;
  error: ApiError | null;
  timeZone: string;
  /** 用户时区尚在加载时，最近同步时间显示 —，避免先显示 UTC 再闪变。 */
  timeZoneReady?: boolean;
  onRetry: () => void;
  /** 手动同步入口：仅在用户主动点击时发送 POST，不在加载时自动触发。 */
  onSync?: (source: DataSource) => void;
  onSyncHealth?: (source: DataSource) => void;
  syncStates?: Record<string, SourceSyncState>;
}

export type SourceSyncState =
  | { status: 'syncing' }
  | { status: 'success'; jobId: number; label: string }
  | { status: 'partial'; jobId: number; label: string; diagnostic?: string }
  | { status: 'failed' | 'cancelled'; label: string; diagnostic?: string };

function syncStateFor(
  syncStates: Record<string, SourceSyncState> | undefined,
  sourceId: number,
): SourceSyncState | undefined {
  return syncStates?.[String(sourceId)];
}

function unsupportedReason(source: DataSource): string | null {
  if (source.source_type === 'garmin_mcp' || source.source_type === 'coros_mcp') {
    if (!source.is_enabled || source.status === 'disabled') return translate('sourceStatus.reasonDisabled');
    if (source.status === 'syncing') return translate('sourceStatus.reasonSyncing');
    if (source.source_type === 'coros_mcp' && source.status !== 'connected') {
      return translate('sourceStatus.reasonConnection');
    }
    return null;
  }
  return translate('sourceStatus.reasonManual');
}

/** 数据源状态与手动同步入口；同步结果只来自后端真实响应。 */
export default function SourceStatusList({
  sources,
  loading,
  error,
  timeZone,
  timeZoneReady = true,
  onRetry,
  onSync,
  onSyncHealth,
  syncStates,
}: SourceStatusListProps) {
  const { t } = useI18n();
  return (
    <Card
      title={t('sourceStatus.title')}
      padding="md"
    >
      {loading ? (
        <Skeleton lines={3} />
      ) : error ? (
        <ErrorPanel title={t('sourceStatus.loadFailed')} error={error} onRetry={onRetry} showRequestId={false} />
      ) : sources.length === 0 ? (
        <EmptyState title={t('sourceStatus.emptyTitle')} description={t('sourceStatus.emptyDescription')} compact />
      ) : (
        <ul className="divide-y divide-line overflow-hidden rounded-panel border border-line">
          {sources.map((source) => {
            const statusMeta = SOURCE_STATUS_META[source.status];
            const label = statusMeta ? t(statusMeta.labelKey) : t('sourceStatus.unknownStatus');
            const variant = statusMeta?.variant ?? 'neutral';
            const state = syncStateFor(syncStates, source.id);
            const reason = unsupportedReason(source);
            const syncing = state?.status === 'syncing';
            const healthReady = !reason;
            return (
              <li key={source.id} className="bg-surface-sunken/50 px-4 py-4">
                <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
                  <span className="text-body font-medium text-ink">{source.name}</span>
                  <span className="text-caption text-ink-muted">{formatSource(source.source_type)}</span>
                  <StatusBadge variant={variant} dot>
                    {label}
                  </StatusBadge>
                  <span className="text-caption text-ink-muted tabular sm:ml-auto">
                    {t('sourceStatus.lastSynced', {
                      value: timeZoneReady ? formatDateTimeInTimeZone(source.last_synced_at, timeZone) : EMPTY_VALUE,
                    })}
                  </span>
                  <button
                    type="button"
                    onClick={() => onSync?.(source)}
                    disabled={Boolean(reason) || syncing || !onSync}
                    title={reason ?? t('sourceStatus.syncTitle')}
                    className="rd-btn rd-btn-secondary"
                  >
                    {syncing ? t('sourceStatus.syncing') : t('sourceStatus.sync')}
                  </button>
                  {onSyncHealth && (source.source_type === 'garmin_mcp' || source.source_type === 'coros_mcp') ? (
                    <button type="button" className="rd-btn rd-btn-secondary"
                      disabled={!healthReady || syncing}
                      onClick={() => onSyncHealth(source)}>
                      {t('sourceStatus.syncHealth')}
                    </button>
                  ) : null}
                </div>
                {state && state.status !== 'syncing' ? (
                  <p
                    className={`mt-2 text-caption ${state.status === 'failed' ? 'text-danger' : 'text-ink-secondary'}`}
                    role={state.status === 'failed' ? 'alert' : 'status'}
                  >
                    {state.label}
                  </p>
                ) : null}
                {state && 'diagnostic' in state && state.diagnostic && (
                  <details className="mt-2 text-caption text-ink-secondary">
                    <summary className="cursor-pointer">{t('sourcesPage.diagnostics')}</summary>
                    <p className="mt-2 break-words">{state.diagnostic}</p>
                  </details>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </Card>
  );
}
