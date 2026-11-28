import { useEffect, useState } from 'react';
import { ApiError, request } from '../../api/client';
import type { DataSource } from '../../api/types';
import Card from '../../components/Card';
import StatusBadge from '../../components/StatusBadge';
import { useI18n, type MessageKey } from '../../i18n';

const PATH = '/desktop/garmin-sidecar';
const MANAGED = 'runnerdata_garmin_sidecar';
const EXTERNAL_NAME = 'Garmin MCP';
const LABEL_KEYS: Record<string, MessageKey> = {
  not_bundled: 'garmin.states.not_bundled',
  stopped: 'garmin.states.stopped',
  authorizing: 'garmin.states.authorizing',
  ready: 'garmin.states.ready',
  starting_or_authorization_required: 'garmin.states.starting_or_authorization_required',
  exited: 'garmin.states.exited',
};

interface SidecarStatus {
  state: string;
  bundled: boolean;
  last_event?: string | null;
}

const AUTH_RESULTS: Record<string, MessageKey> = {
  garmin_auth_succeeded: 'garmin.authComplete',
  garmin_auth_cancelled: 'garmin.authCancelled',
  garmin_auth_failed: 'garmin.authFailed',
  garmin_auth_invalid_credentials: 'garmin.authInvalidCredentials',
  garmin_auth_invalid_mfa: 'garmin.authInvalidMfa',
  garmin_auth_network: 'garmin.authNetwork',
  garmin_auth_rate_limited: 'garmin.authRateLimited',
  garmin_auth_verification_failed: 'garmin.authVerificationFailed',
};

export default function GarminSidecarCard({ externalSource, registered, onRegistered }: {
  externalSource?: DataSource;
  registered: boolean;
  onRegistered: () => void;
}) {
  const { t } = useI18n();
  const [status, setStatus] = useState<SidecarStatus>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [externalError, setExternalError] = useState('');

  async function testExternal() {
    setBusy(true);
    setExternalError('');
    try {
      const source = externalSource ?? await request<DataSource>('/sources', {
        method: 'POST',
        body: { source_type: 'garmin_mcp', implementation: 'Taxuspt/garmin_mcp', name: EXTERNAL_NAME },
      });
      const result = await request<{ ok: boolean; message: string }>(`/sources/${source.id}/test`, { method: 'POST' });
      if (!result.ok) setExternalError(result.message);
    } catch (cause) {
      setExternalError(ApiError.from(cause).message);
    } finally {
      onRegistered();
      setBusy(false);
    }
  }

  async function refresh(signal?: AbortSignal) {
    try {
      setStatus(await request<SidecarStatus>(PATH, { signal }));
    } catch (cause) {
      if (!signal?.aborted) setError(ApiError.from(cause).message);
    }
  }

  useEffect(() => {
    const controller = new AbortController();
    void refresh(controller.signal);
    return () => controller.abort();
  }, []);

  async function run(action: 'authorize' | 'start' | 'stop' | 'register') {
    setBusy(true);
    setError('');
    try {
      if (action === 'register') {
        await request<DataSource>('/sources', {
          method: 'POST',
          body: { source_type: 'garmin_mcp', implementation: MANAGED, name: 'Garmin（本机）' },
        });
        onRegistered();
      } else {
        setStatus(await request<SidecarStatus>(`${PATH}/${action}`, { method: 'POST' }));
      }
    } catch (cause) {
      setError(ApiError.from(cause).message);
    } finally {
      setBusy(false);
    }
  }

  const state = status?.state ?? '';
  useEffect(() => {
    if (state !== 'authorizing' && state !== 'starting_or_authorization_required') return;
    const controller = new AbortController();
    const timer = window.setInterval(() => { void refresh(controller.signal); }, 1500);
    return () => {
      window.clearInterval(timer);
      controller.abort();
    };
  }, [state]);

  const running = state === 'ready' || state === 'starting_or_authorization_required';
  const result = status?.last_event ? AUTH_RESULTS[status.last_event] : undefined;
  const button = 'rd-btn rd-btn-secondary';
  return (
    <Card title={t('garmin.title')} actions={
      <StatusBadge variant={state === 'ready' ? 'success' : 'neutral'} dot={state === 'ready'}>
        {LABEL_KEYS[state] ? t(LABEL_KEYS[state]) : error ? t('garmin.statusFailed') : t('garmin.statusLoading')}
      </StatusBadge>
    }>
      <details className="mb-4 space-y-2 border-b border-line pb-4" open={status?.bundled ? undefined : true}>
        <summary className="cursor-pointer text-caption font-medium">{t('garmin.existingMcpTitle')}</summary>
        <p className="text-caption text-ink-secondary">{t('garmin.existingMcp')}</p>
        <button type="button" className={button} disabled={busy} onClick={() => void testExternal()}>
          {t(externalSource ? 'garmin.testExisting' : 'garmin.connectExisting')}
        </button>
        {externalError ? <p role="alert" className="text-caption text-danger">{externalError}</p> : null}
      </details>
      {status?.bundled ? (
        <>
          <p className="mb-4 text-caption text-ink-secondary">{t('garmin.intro')}</p>
          <div className="flex flex-wrap gap-2">
            <button type="button" className="rd-btn rd-btn-primary" disabled={busy || running || state === 'authorizing'} onClick={() => void run('authorize')}>{t('garmin.login')}</button>
            <button type="button" className={button} disabled={busy || running || state === 'authorizing'} onClick={() => void run('start')}>{t('garmin.start')}</button>
            <button type="button" className={button} disabled={busy || (!running && state !== 'authorizing')} onClick={() => void run('stop')}>
              {t(state === 'authorizing' ? 'garmin.cancelLogin' : 'garmin.stop')}
            </button>
            <button type="button" className={button} disabled={busy || state !== 'ready' || registered} onClick={() => void run('register')}>{t('garmin.register')}</button>
          </div>
        </>
      ) : null}
      <button type="button" className={`rd-btn rd-btn-ghost -ml-2 ${status?.bundled ? 'mt-3' : ''}`} disabled={busy} onClick={() => { setError(''); void refresh(); }}>{t('garmin.refresh')}</button>
      {error ? <p role="alert" className="mt-3 text-caption text-danger">{error}</p> : null}
      {result ? <p role="status" className="mt-3 text-caption text-ink-secondary">{t(result)}</p> : null}
    </Card>
  );
}
