/** 一键授权卡片：授权日常数据与分析（只读），并展示覆盖状态与撤销入口。
 *
 * 对应任务书 §6：用户在权限管理页点一次即覆盖已登记的只读能力；
 * Schema 变化只重新确认变化部分；撤销立即回到逐项确认。
 */
import { useCallback, useEffect, useState } from 'react';
import { ApiError } from '../../api/client';
import {
  type GrantReport,
  getCapabilityGrants,
  grantCapabilityBundle,
  revokeCapabilityBundle,
} from '../../api/capabilityGrants';
import { useI18n } from '../../i18n';
import StatusBadge from '../../components/StatusBadge';

const STATUS_KEY = {
  granted: 'capabilityBundle.statusGranted',
  pending_schema: 'capabilityBundle.statusPending',
  schema_changed: 'capabilityBundle.statusChanged',
  not_granted: 'capabilityBundle.statusMissing',
} as const;

export default function CapabilityBundleCard() {
  const { t } = useI18n();
  const [report, setReport] = useState<GrantReport | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);
  const [expanded, setExpanded] = useState(false);

  const load = useCallback(async (signal?: AbortSignal) => {
    try {
      setReport(await getCapabilityGrants({ signal }));
      setError(null);
    } catch (cause) {
      if (!signal?.aborted) setError(ApiError.from(cause));
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    return () => controller.abort();
  }, [load]);

  const run = useCallback(async (action: () => Promise<GrantReport>) => {
    setBusy(true);
    try {
      setReport(await action());
      setError(null);
    } catch (cause) {
      setError(ApiError.from(cause));
    } finally {
      setBusy(false);
    }
  }, []);

  const totals = report?.totals;
  const fullyGranted = totals ? totals.granted === totals.tools && totals.tools > 0 : false;

  return (
    <section className="rounded-panel border border-line bg-surface p-4" aria-label={t('capabilityBundle.title')}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-subtitle font-medium text-ink">{t('capabilityBundle.title')}</h2>
          <p className="mt-1 text-caption text-ink-secondary">{t('capabilityBundle.description')}</p>
        </div>
        {totals && (
          <StatusBadge variant={fullyGranted ? 'success' : totals.granted > 0 ? 'neutral' : 'warning'}>
            {t('capabilityBundle.coverage', { granted: String(totals.granted), total: String(totals.tools) })}
          </StatusBadge>
        )}
      </div>

      {error && <p role="alert" className="mt-3 text-caption text-danger">{error.code}: {error.message}</p>}

      <div className="mt-3 flex flex-wrap items-center gap-2">
        <button
          type="button"
          className="rounded-control bg-accent px-3 py-1.5 text-caption font-medium text-on-accent disabled:opacity-50"
          disabled={busy}
          onClick={() => void run(() => grantCapabilityBundle())}
        >
          {t('capabilityBundle.grantAll')}
        </button>
        <button
          type="button"
          className="rounded-control border border-line px-3 py-1.5 text-caption disabled:opacity-50"
          disabled={busy || !totals || totals.granted === 0}
          onClick={() => void run(() => revokeCapabilityBundle())}
        >
          {t('capabilityBundle.revokeAll')}
        </button>
        <button type="button" className="text-caption text-accent"
          aria-expanded={expanded} onClick={() => setExpanded((value) => !value)}>
          {expanded ? t('capabilityBundle.hideDetail') : t('capabilityBundle.showDetail')}
        </button>
      </div>

      {expanded && report && (
        <div className="mt-3 space-y-3">
          {Object.entries(report.providers).map(([provider, info]) => (
            <details key={provider} className="rounded-card border border-line p-2">
              <summary className="cursor-pointer text-caption font-medium">
                {provider} · {info.granted ? t('capabilityBundle.granted') : t('capabilityBundle.notGranted')}
                {info.changed_count > 0 && ` · ${t('capabilityBundle.changedCount', { count: String(info.changed_count) })}`}
              </summary>
              <ul className="mt-2 space-y-1">
                {info.tools.map((tool) => (
                  <li key={tool.tool} className="flex flex-wrap items-center gap-2 text-[12px]">
                    <code className="min-w-0 flex-1 truncate">{tool.tool}</code>
                    <span className="text-ink-tertiary">{tool.category}</span>
                    <StatusBadge variant={tool.status === 'granted' ? 'success' : tool.status === 'schema_changed' ? 'warning' : 'neutral'}>
                      {t(STATUS_KEY[tool.status])}
                    </StatusBadge>
                  </li>
                ))}
              </ul>
              <button type="button" className="mt-2 text-caption text-danger disabled:opacity-50"
                disabled={busy || !info.granted}
                onClick={() => void run(() => revokeCapabilityBundle(provider))}>
                {t('capabilityBundle.revokeProvider', { provider })}
              </button>
            </details>
          ))}
        </div>
      )}
    </section>
  );
}
