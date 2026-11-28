import type { ReactNode } from 'react';
import Skeleton from './Skeleton';
import StatusBadge from './StatusBadge';
import { useApi } from '../hooks/useApi';
import { getHealth } from '../api/system';
import type { HealthResponse } from '../api/types';
import { useI18n } from '../i18n';

export interface HealthStatusPanelProps {
  /** 右上角附加操作 */
  actions?: ReactNode;
}

/**
 * 后端健康状态面板（当前未挂载，保留供后续接入）：唯一数据来源 GET /api/v1/system/health。
 * 失败时明确显示"后端未连接"，并展示归一化错误（code / http_status / request_id），
 * 不展示任何推测数据、示例版本号或缓存值。
 */
export default function HealthStatusPanel({ actions }: HealthStatusPanelProps) {
  const { t } = useI18n();
  const { data, error, loading, reload } = useApi<HealthResponse>(() => getHealth(), []);

  const badge = loading ? (
    <StatusBadge variant="neutral" dot>
      {t('health.detecting')}
    </StatusBadge>
  ) : error ? (
    <StatusBadge variant="danger" dot>
      {t('health.disconnected')}
    </StatusBadge>
  ) : data?.status === 'degraded' ? (
    <StatusBadge variant="warning" dot>
      {t('health.degradedRun')}
    </StatusBadge>
  ) : (
    <StatusBadge variant="success" dot>
      {t('health.connectedShort')}
    </StatusBadge>
  );

  let body: ReactNode;
  if (loading) {
    body = <Skeleton lines={3} className="max-w-md" />;
  } else if (error) {
    body = (
      <div>
        <p className="text-body font-semibold text-danger">{t('health.disconnected')}</p>
        <p className="mt-1 text-caption text-ink-secondary">
          {t('health.noResponseLine', { endpoint: 'GET /api/v1/system/health' })}
        </p>
        <dl className="mt-3 grid grid-cols-1 gap-x-6 gap-y-1 text-[12px] sm:grid-cols-2">
          <div className="flex gap-2">
            <dt className="text-ink-muted">code</dt>
            <dd className="font-mono text-ink">{error.code}</dd>
          </div>
          <div className="flex gap-2">
            <dt className="text-ink-muted">http_status</dt>
            <dd className="font-mono text-ink">{error.network ? t('health.noResponse') : error.http_status || '—'}</dd>
          </div>
          <div className="flex gap-2 sm:col-span-2">
            <dt className="text-ink-muted">message</dt>
            <dd className="break-all text-ink">{error.message}</dd>
          </div>
          <div className="flex gap-2 sm:col-span-2">
            <dt className="text-ink-muted">request_id</dt>
            <dd className="font-mono text-ink">{error.request_id || '—'}</dd>
          </div>
        </dl>
        <button type="button" onClick={reload} className="rd-btn rd-btn-primary mt-4">
          {t('health.recheck')}
        </button>
      </div>
    );
  } else if (data) {
    body = (
      <dl className="grid grid-cols-1 gap-x-6 gap-y-2 text-caption sm:grid-cols-2">
        {(
          [
            ['status', data.status],
            ['db', data.db],
            ['version', data.version || '—'],
            ['migration', data.migration || '—'],
          ] as const
        ).map(([label, value]) => (
          <div key={label} className="flex gap-2">
            <dt className="w-20 text-ink-muted">{label}</dt>
            <dd className="font-mono text-ink">{value}</dd>
          </div>
        ))}
      </dl>
    );
  } else {
    body = <p className="text-caption text-ink-muted">{t('health.noResult')}</p>;
  }

  return (
    <section className="rd-card p-5">
      <header className="mb-3 flex items-start justify-between gap-3">
        <div>
          <h2 className="text-subtitle font-semibold text-ink">{t('health.panelTitle')}</h2>
          <p className="mt-1 text-caption text-ink-secondary">{t('health.panelSource')}</p>
        </div>
        <div className="flex items-center gap-2">
          {badge}
          {actions}
        </div>
      </header>
      {body}
    </section>
  );
}
