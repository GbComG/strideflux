import { useEffect, useState } from 'react';
import { ApiError } from '../../api/client';
import {
  getCorosOAuthStatus,
  logoutCoros,
  startCorosOAuth,
  testCorosConnection,
  type CorosOAuthStatus,
} from '../../api/sources';
import Card from '../../components/Card';
import ConfirmDialog from '../../components/ConfirmDialog';
import StatusBadge from '../../components/StatusBadge';
import { useToast } from '../../components/Toast';
import { useI18n, type MessageKey } from '../../i18n';

const STATE_KEYS: Record<string, MessageKey> = {
  not_connected: 'corosAuth.state.not_connected',
  authorized: 'corosAuth.state.authorized',
  connected: 'corosAuth.state.connected',
  connecting: 'corosAuth.state.connecting',
  connection_test_failed: 'corosAuth.state.connection_test_failed',
  reauthorization_required: 'corosAuth.state.reauthorization_required',
};

export default function CorosAuthorizationCard({ onChanged }: { onChanged?: () => void }) {
  const { t, locale } = useI18n();
  const { push } = useToast();
  const [status, setStatus] = useState<CorosOAuthStatus>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [callbackError, setCallbackError] = useState(
    () => new URLSearchParams(window.location.search).get('coros') === 'error',
  );
  const [confirmOpen, setConfirmOpen] = useState(false);

  async function refresh(signal?: AbortSignal) {
    try {
      const latest = await getCorosOAuthStatus({ signal });
      if (signal?.aborted) return;
      setStatus(latest);
      if (status?.source_status === 'connecting' && latest.source_status !== 'connecting') onChanged?.();
      setError('');
    } catch (cause) {
      if (!signal?.aborted) setError(ApiError.from(cause).message);
    }
  }

  useEffect(() => {
    const controller = new AbortController();
    void refresh(controller.signal);
    return () => controller.abort();
  }, []);

  const connectionPending = status?.source_status === 'connecting';
  useEffect(() => {
    if (!connectionPending) return;
    const controller = new AbortController();
    async function poll() {
      await refresh(controller.signal);
      if (!controller.signal.aborted) timer = window.setTimeout(() => void poll(), 1000);
    }
    let timer = window.setTimeout(() => void poll(), 1000);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [connectionPending]);

  async function connect() {
    setBusy(true);
    setError('');
    setCallbackError(false);
    try {
      const result = await startCorosOAuth(status?.source_id ?? undefined);
      window.location.assign(result.authorization_url);
    } catch (cause) {
      setError(ApiError.from(cause).message);
      setBusy(false);
    }
  }

  async function logout() {
    setBusy(true);
    setError('');
    try {
      await logoutCoros(status?.source_id ?? undefined);
      await refresh();
      onChanged?.();
      push('corosAuth.cleared', 'success');
    } catch (cause) {
      setError(ApiError.from(cause).message);
    } finally {
      setBusy(false);
      setConfirmOpen(false);
    }
  }

  async function testConnection(sourceId: number) {
    setBusy(true);
    setCallbackError(false);
    try {
      const result = await testCorosConnection(sourceId);
      await refresh();
      if (!result.ok) setError(result.message);
      onChanged?.();
    } catch (cause) {
      setError(ApiError.from(cause).message);
    } finally {
      setBusy(false);
    }
  }

  const authorized = Boolean(status?.authorized);
  const needsReauthorization = status?.source_status === 'reauthorization_required'
    || status?.state === 'reauthorization_required';
  const sourceId = status?.source_id;
  const connectionFailed = authorized && status?.source_status === 'connection_test_failed';
  const state = needsReauthorization ? 'reauthorization_required'
    : connectionPending ? 'connecting'
    : connectionFailed ? 'connection_test_failed'
    : authorized && status?.source_status === 'connected' ? 'connected'
    : status?.state ?? 'not_connected';
  const stateLabel = status ? (STATE_KEYS[state] ? t(STATE_KEYS[state]) : state) : t('corosAuth.loading');
  const badgeVariant = state === 'connected' ? 'success'
    : needsReauthorization || connectionFailed || connectionPending ? 'warning' : 'neutral';

  const expiryLabel = (value: string | null): string => {
    if (!value) return t('corosAuth.serverSession');
    const date = new Date(value);
    return Number.isNaN(date.getTime())
      ? value
      : new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeStyle: 'short' }).format(date);
  };

  return (
    <Card
      title={t('corosAuth.title')}
      description={t('corosAuth.description')}
      actions={<StatusBadge variant={badgeVariant} dot>{stateLabel}</StatusBadge>}
    >
      {callbackError && <p role="alert">{t('corosAuth.callbackError')}</p>}
      <div className="mt-3 flex flex-wrap gap-2">
        <button type="button" className="rd-btn rd-btn-primary" disabled={busy || connectionPending} onClick={() => void connect()}>
          {busy ? t('common.loading') : authorized ? t('corosAuth.reauthorize') : t('corosAuth.connect')}
        </button>
        {connectionFailed && sourceId != null && (
          <button type="button" className="rd-btn rd-btn-ghost" disabled={busy}
            onClick={() => void testConnection(sourceId)}>
            {t('corosAuth.retryConnection')}
          </button>
        )}
        <button
          type="button"
          className="rd-btn rd-btn-secondary"
          disabled={busy || !authorized}
          onClick={() => setConfirmOpen(true)}
        >
          {t('corosAuth.clear')}
        </button>
        <button
          type="button"
          className="rd-btn rd-btn-ghost"
          disabled={busy}
          onClick={() => { setError(''); void refresh(); }}
        >
          {t('corosAuth.refresh')}
        </button>
      </div>
      {error ? <p role="alert" className="mt-3 text-caption text-danger">{error}</p> : null}
      {authorized && (
        <details className="mt-3 text-caption text-ink-secondary">
          <summary className="cursor-pointer">{t('sourcesPage.diagnostics')}</summary>
          <div className="mt-2 flex flex-wrap gap-x-6 gap-y-2">
            <span>{t('corosAuth.refreshToken', { value: status?.has_refresh_token ? t('corosAuth.yes') : t('corosAuth.no') })}</span>
            <span>{t('corosAuth.expires', { value: expiryLabel(status?.expires_at ?? null) })}</span>
            <span>{t('corosAuth.scope', { value: status?.scope ?? '—' })}</span>
          </div>
        </details>
      )}
      <ConfirmDialog
        open={confirmOpen}
        destructive
        busy={busy}
        title={t('corosAuth.clearConfirmTitle')}
        description={t('corosAuth.clearConfirmBody')}
        confirmLabel={t('corosAuth.clear')}
        onConfirm={() => void logout()}
        onCancel={() => setConfirmOpen(false)}
      />
    </Card>
  );
}
