import { useState } from 'react';
import { ApiError } from '../../api/client';
import PlanWeekReview, { applyPlanIntent, type ActivePlan } from './PlanWeekReview';
import { useI18n, type MessageKey } from '../../i18n';

export type SavedPlanStatus = 'draft' | 'confirmed' | 'active' | 'completed' | 'archived' | 'superseded';

export const PLAN_STATUS_KEYS: Record<SavedPlanStatus, MessageKey> = {
  draft: 'planStatus.draft',
  confirmed: 'planStatus.confirmed',
  active: 'planStatus.active',
  completed: 'planStatus.completed',
  archived: 'planStatus.archived',
  superseded: 'planStatus.superseded',
};

export type SavedPlan = ActivePlan & { status: SavedPlanStatus };

export default function SavedPlanActions<T extends SavedPlan>({
  plan, onPlan,
}: { plan: T; onPlan: (plan: T) => void }) {
  const { t } = useI18n();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function act(action: 'confirm' | 'activate') {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      onPlan(await applyPlanIntent<T>({ action, plan_id: plan.id }));
    } catch (cause) {
      setError(ApiError.from(cause).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-3">
      <p className="text-caption text-ink-secondary" role="status">
        {t(PLAN_STATUS_KEYS[plan.status])} · {t('trainingPlans.planId', { id: plan.id })}
      </p>
      {error ? <p className="text-caption text-danger" role="alert">{error}</p> : null}
      <div className="flex flex-wrap gap-2">
        {plan.status === 'draft' ? (
          <button type="button" className="rd-btn rd-btn-primary" disabled={busy} onClick={() => void act('confirm')}>
            {busy ? t('common.saving') : t('trainingPlans.confirm')}
          </button>
        ) : null}
        {plan.status === 'confirmed' ? (
          <button type="button" className="rd-btn rd-btn-primary" disabled={busy} onClick={() => void act('activate')}>
            {busy ? t('common.saving') : t('trainingPlans.activate')}
          </button>
        ) : null}
      </div>
      {plan.status === 'active' && plan.weeks?.length > 0 ? (
        <PlanWeekReview plan={plan} onPlan={(updated) => onPlan({ ...plan, ...updated })} />
      ) : null}
    </div>
  );
}
