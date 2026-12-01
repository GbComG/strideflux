/** 计划草稿确认卡：Agent 生成的计划只有经过这里才会「正式生效」。
 *
 * 对应负责人规范：正式生效必须用户确认；确认生成新版本、旧版全文保留。
 */
import { useCallback, useEffect, useState } from 'react';
import { ApiError } from '../../api/client';
import {
  type AssetSnapshot,
  type PlanVersionContent,
  confirmTrainingPlan,
  getTrainingAssets,
  getTrainingPlan,
} from '../../api/trainingAssets';
import { useI18n } from '../../i18n';
import StatusBadge from '../../components/StatusBadge';

function todayIso(): string {
  const now = new Date();
  const offset = now.getTimezoneOffset();
  return new Date(now.getTime() - offset * 60_000).toISOString().slice(0, 10);
}

export default function PlanConfirmCard() {
  const { t } = useI18n();
  const [snapshot, setSnapshot] = useState<AssetSnapshot | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [plan, setPlan] = useState<PlanVersionContent | null>(null);
  const [effectiveFrom, setEffectiveFrom] = useState(todayIso());
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const loadSnapshot = useCallback(async (signal?: AbortSignal) => {
    try {
      const data = await getTrainingAssets({ signal });
      setSnapshot(data);
      setSelected((current) => current ?? data.plans[0]?.plan_id ?? null);
    } catch (cause) {
      if (!signal?.aborted) setError(ApiError.from(cause));
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void loadSnapshot(controller.signal);
    return () => controller.abort();
  }, [loadSnapshot]);

  useEffect(() => {
    if (!selected) {
      setPlan(null);
      return;
    }
    const controller = new AbortController();
    void (async () => {
      try {
        setPlan(await getTrainingPlan(selected, undefined, { signal: controller.signal }));
      } catch (cause) {
        if (!controller.signal.aborted) setError(ApiError.from(cause));
      }
    })();
    return () => controller.abort();
  }, [selected]);

  const confirm = useCallback(async () => {
    if (!plan || busy) return;
    setBusy(true);
    setNotice(null);
    try {
      const result = await confirmTrainingPlan(plan.plan_id, plan.version, effectiveFrom);
      setNotice(t('planConfirm.confirmed', { version: String(result.version), date: result.effective_from }));
      setError(null);
      await loadSnapshot();
      setPlan(await getTrainingPlan(plan.plan_id));
    } catch (cause) {
      setError(ApiError.from(cause));
    } finally {
      setBusy(false);
    }
  }, [busy, effectiveFrom, loadSnapshot, plan, t]);

  if (snapshot && snapshot.plans.length === 0) {
    return (
      <section className="rounded-panel border border-line bg-surface p-4">
        <h2 className="text-subtitle font-medium text-ink">{t('planConfirm.title')}</h2>
        <p className="mt-1 text-caption text-ink-secondary">{t('planConfirm.empty')}</p>
      </section>
    );
  }

  return (
    <section className="rounded-panel border border-line bg-surface p-4" aria-label={t('planConfirm.title')}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-subtitle font-medium text-ink">{t('planConfirm.title')}</h2>
        {plan && (
          <StatusBadge variant={plan.confirmed_by_user ? 'success' : 'warning'}>
            {plan.confirmed_by_user ? t('planConfirm.effective') : t('planConfirm.draft')}
          </StatusBadge>
        )}
      </div>

      {error && <p role="alert" className="mt-2 text-caption text-danger">{error.code}: {error.message}</p>}
      {notice && <p className="mt-2 text-caption text-success">{notice}</p>}

      {snapshot && snapshot.plans.length > 0 && (
        <div className="mt-3 space-y-3">
          <label className="flex flex-wrap items-center gap-2 text-caption">
            <span className="text-ink-secondary">{t('planConfirm.choosePlan')}</span>
            <select
              className="rounded-control border border-line bg-surface px-2 py-1"
              value={selected ?? ''}
              onChange={(event) => { setSelected(event.target.value); setNotice(null); }}
            >
              {snapshot.plans.map((item) => (
                <option key={item.plan_id} value={item.plan_id}>
                  {item.plan_id} · v{item.latest}
                </option>
              ))}
            </select>
          </label>

          {plan && (
            <dl className="grid gap-1 text-caption text-ink-secondary">
              <div className="flex gap-2"><dt>{t('planConfirm.version')}</dt><dd className="text-ink">v{plan.version}</dd></div>
              <div className="flex gap-2"><dt>{t('planConfirm.reason')}</dt><dd className="text-ink">{plan.reason}</dd></div>
              <div className="flex gap-2"><dt>{t('planConfirm.diff')}</dt><dd className="text-ink">{plan.diff_summary || '—'}</dd></div>
              <div className="flex gap-2"><dt>{t('planConfirm.effectiveFrom')}</dt><dd className="text-ink">{plan.effective_from ?? '—'}</dd></div>
            </dl>
          )}

          {plan && !plan.confirmed_by_user && (
            <div className="flex flex-wrap items-end gap-2">
              <label className="flex flex-col gap-1 text-caption">
                <span className="text-ink-secondary">{t('planConfirm.effectiveFrom')}</span>
                <input type="date" className="rounded-control border border-line bg-surface px-2 py-1"
                  value={effectiveFrom} onChange={(event) => setEffectiveFrom(event.target.value)} />
              </label>
              <button type="button"
                className="rounded-control bg-accent px-3 py-1.5 text-caption font-medium text-on-accent disabled:opacity-50"
                disabled={busy || !effectiveFrom}
                onClick={() => void confirm()}>
                {busy ? t('planConfirm.confirming') : t('planConfirm.confirm')}
              </button>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
