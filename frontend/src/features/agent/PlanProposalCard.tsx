import { useState } from 'react';
import { ApiError, request } from '../../api/client';
import { useApi } from '../../hooks/useApi';
import PlanWeekReview, { applyPlanIntent, type ActivePlan } from './PlanWeekReview';
import { formatDistanceMeters, formatDuration, formatPace } from '../../lib/format';
import { useI18n, translate } from '../../i18n';

export interface PlanPreview {
  draft: {
    title: string;
    weeks: { week_start: string; week_end: string; sessions: { session_date: string; session_type: string; content?: string | null;
      target_distance_m?: number | null; target_duration_s?: number | null;
      target_pace_s_per_km?: number | null; target_hr_zone?: string | null }[] }[];
  };
}

type Plan = ActivePlan & { status: 'draft' | 'confirmed' | 'active' | 'completed' | 'archived' | 'superseded' };
function statusLabels() {
  return { draft: translate('planProposalCard.draftSaved'), confirmed: translate('planProposalCard.planConfirmed'), active: translate('planProposalCard.planActivated'), completed: translate('planProposalCard.planCompleted'), archived: translate('planProposalCard.planArchived'), superseded: translate('planProposalCard.planSuperseded') };
}

export default function PlanProposalCard({ preview, requestKey }: { preview: PlanPreview; requestKey: string }) {
  const { t } = useI18n();
  const [updatedPlan, setPlan] = useState<Plan | null>(null);
  const restored = useApi(() => request<Plan | null>('/agent/plans/by-request/' + requestKey), [requestKey]);
  const plan = updatedPlan ?? restored.data;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function act(action: 'save' | 'confirm' | 'activate') {
    if (busy || (action !== 'save' && !plan)) return;
    const intent = action === 'save'
      ? { action, request_key: requestKey, draft: preview.draft }
      : { action, plan_id: plan?.id };
    setBusy(true);
    setError(null);
    try {
      setPlan(await applyPlanIntent<Plan>(intent));
    } catch (cause) {
      setError(ApiError.from(cause).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-label={t('planProposalCard.trainingPlanDraft')} className="mt-3 space-y-2 border-t border-line pt-3 text-caption">
      <p className="font-medium">{t('planProposalCard.trainingPlanDraft2', { title: preview.draft.title })}</p>
      <details>
        <summary>{t('planProposalCard.viewSessions')}</summary>
        {preview.draft.weeks.map((week) => <div key={week.week_start} className="mt-2">
          <p>{t('planProposalCard.to', { week_start: week.week_start, week_end: week.week_end })}</p>
          <ul>{week.sessions.map((session, index) => <li key={index}>
            {session.session_date} · {session.session_type}
            {session.target_distance_m != null && ' · ' + formatDistanceMeters(session.target_distance_m) + ' km'}
            {session.target_duration_s != null && ' · ' + formatDuration(session.target_duration_s)}
            {session.target_pace_s_per_km != null && ' · ' + formatPace(session.target_pace_s_per_km) + ' /km'}
            {session.target_hr_zone && ' · ' + session.target_hr_zone}
            {session.content ? ' · ' + session.content : ''}
          </li>)}</ul>
        </div>)}
      </details>
      {plan && <p role="status">{t('planProposalCard.id', { v1: statusLabels()[plan.status], id: plan.id })}</p>}
      {plan?.status === 'active' && plan.weeks?.length > 0 && <PlanWeekReview
        plan={plan} onPlan={(updated) => setPlan({ ...updated, status: 'active' })} />}
      {error && <p role="alert">{error}</p>}
      {restored.loading && !plan && <p role="status">{t('planProposalCard.loadingDraftStatus')}</p>}
      {restored.error && !plan && <p role="alert">{restored.error.message}{' '}
        <button type="button" onClick={restored.reload}>{t('planProposalCard.retryLoading')}</button></p>}
      {!plan && !restored.loading && !restored.error && <button type="button" disabled={busy} onClick={() => void act('save')}>{t('planProposalCard.saveDraft')}</button>}
      {plan?.status === 'draft' && <button type="button" disabled={busy} onClick={() => void act('confirm')}>{t('planProposalCard.confirmPlan')}</button>}
      {plan?.status === 'confirmed' && <button type="button" disabled={busy} onClick={() => void act('activate')}>{t('planProposalCard.activatePlan')}</button>}
    </section>
  );
}
