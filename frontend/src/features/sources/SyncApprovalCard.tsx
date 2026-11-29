import { useEffect, useState } from 'react';
import { cancelSyncApproval, decideSyncApproval, getSyncApproval, type SyncApprovalState } from '../../api/sources';
import { ApiError } from '../../api/client';
import Card from '../../components/Card';
import StatusBadge from '../../components/StatusBadge';
import { useI18n, type MessageKey } from '../../i18n';

export default function SyncApprovalCard({ sourceId, flowId, sourceName }: {
  sourceId: number; flowId: string; sourceName?: string;
}) {
  const { t } = useI18n();
  const [snapshot, setSnapshot] = useState<SyncApprovalState>();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [decided, setDecided] = useState('');
  const [cancellationRequested, setCancellationRequested] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    let timer: number;
    async function poll() {
      try {
        const next = await getSyncApproval(sourceId, flowId, controller.signal);
        if (!controller.signal.aborted) setSnapshot(next);
      } catch (cause) {
        const failure = ApiError.from(cause);
        if (!controller.signal.aborted && failure.http_status !== 404) setError(failure.message);
      } finally {
        if (!controller.signal.aborted) timer = window.setTimeout(() => void poll(), 650);
      }
    }
    void poll();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [sourceId, flowId]);

  const challenge = snapshot?.challenge;
  const current = challenge && challenge.id !== decided && !cancellationRequested ? challenge : null;
  const serverState = snapshot?.state;
  const terminal = serverState === 'CANCELLED' || serverState === 'SYNCED' || serverState === 'FAILED';
  const state = terminal ? serverState
    : cancellationRequested ? 'CANCELLING'
    : challenge && !current ? 'APPROVED' : serverState ?? 'CONNECTED';

  async function resolve(decision: 'approve' | 'reject' | 'cancel') {
    setBusy(true);
    setError('');
    try {
      if (decision === 'cancel') {
        await cancelSyncApproval(sourceId, flowId);
        setCancellationRequested(true);
      } else if (current) {
        setSnapshot(await decideSyncApproval(sourceId, flowId, current, decision));
        setDecided(current.id);
        if (decision === 'reject') setCancellationRequested(true);
      }
    } catch (cause) {
      setError(ApiError.from(cause).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card title={t('syncApproval.title')} actions={
      <span role="status"><StatusBadge variant={current ? 'warning' : 'info'}>
        {t(('syncApproval.states.' + state) as MessageKey)}
      </StatusBadge></span>
    }>
      {state === 'CANCELLING' && (
        <p className="text-caption text-ink-secondary">
          {t(snapshot?.request_in_flight ? 'syncApproval.waitingForDispatch' : 'syncApproval.stopping')}
        </p>
      )}
      {current && <>
        <p className="text-body font-semibold">{current.provider === 'garmin' ? 'Garmin' : 'COROS'} · {
          t(('syncApproval.data.' + current.category) as MessageKey)
        }</p>
        <p className="mt-2 text-caption text-ink-secondary">{t(
          current.purpose === 'health' ? 'syncApproval.healthPurpose' : 'syncApproval.activityPurpose',
        )}</p>
        {sourceName && <p className="mt-2 break-words text-caption text-ink-secondary">{sourceName}</p>}
        <p className="mt-4 text-caption font-medium">{t('syncApproval.parameters')}</p>
        {Object.keys(current.arguments).length > 0 ?
          <dl className="mt-2 space-y-2 text-caption">
            {Object.entries(current.arguments).map(([name, value]) => (
              <div key={name} className="flex flex-wrap gap-x-3">
                <dt className="break-all text-ink-secondary">{name}</dt>
                <dd className="min-w-0 break-all font-medium">{JSON.stringify(value)}</dd>
              </div>
            ))}
          </dl> : <p className="mt-2 text-caption text-ink-secondary">{t('syncApproval.noParameters')}</p>}
        <p className="mt-4 text-caption text-ink-secondary">{t('syncApproval.once')}</p>
        <details className="mt-3 text-caption text-ink-secondary">
          <summary className="cursor-pointer">{t('sourcesPage.diagnostics')}</summary>
          <p className="mt-2 break-all">{current.tool}</p>
          <p className="mt-1 break-all">Schema SHA-256 {current.schema_hash}</p>
          <p className="mt-1 break-all">{t('syncApproval.argumentHash')} {current.arguments_hash}</p>
          <pre className="mt-2 max-h-52 overflow-auto whitespace-pre-wrap break-all">{JSON.stringify(current.schema, null, 2)}</pre>
        </details>
      </>}
      <div className="mt-4 flex flex-wrap gap-2">
        {current ? <>
          <button className="rd-btn rd-btn-primary" disabled={busy} onClick={() => void resolve('approve')}>{t('syncApproval.approve')}</button>
          <button className="rd-btn rd-btn-secondary" disabled={busy} onClick={() => void resolve('reject')}>{t('syncApproval.reject')}</button>
        </> : snapshot && ['CONNECTED', 'APPROVED', 'SYNCING'].includes(state) && (
          <button className="rd-btn rd-btn-secondary" disabled={busy} onClick={() => void resolve('cancel')}>{t('syncApproval.cancel')}</button>
        )}
      </div>
      {error && <p role="alert" className="mt-2 text-caption text-danger">{error}</p>}
    </Card>
  );
}
