import { useState } from 'react';
import { Link } from 'react-router-dom';
import { ApiError, request } from '../../api/client';
import { useApi } from '../../hooks/useApi';
import { formatDistanceMeters } from '../../lib/format';
import { useI18n } from '../../i18n';

export interface ActivePlan {
  id: number;
  weeks: { week_index: number; sessions: { id: number; session_date: string; match_revision: number; matched_activity_id: number | null }[] }[];
}

type Candidate = { activity_id: number; local_date: string; score: number };
type MatchPreview = { sessions: { session_id: number; status: 'candidate' | 'ambiguous' | 'unmatched'; candidates: Candidate[] }[] };
type Progress = {
  planned_sessions: number;
  completed_sessions: number;
  adjusted_sessions: number;
  missed_sessions: number;
  confirmed_running_distance_m: number;
};

export async function applyPlanIntent<T>(intent: object): Promise<T> {
  const { approval_token } = await request<{ approval_token: string }>('/agent/plans/approvals', { method: 'POST', body: intent });
  return request<T>('/agent/plans/actions', { method: 'POST', body: { intent, approval_token } });
}

export default function PlanWeekReview({ plan, onPlan }: { plan: ActivePlan; onPlan: (plan: ActivePlan) => void }) {
  const { t } = useI18n();
  const [weekIndex, setWeekIndex] = useState(plan.weeks[0]?.week_index ?? 1);
  const week = plan.weeks.find((item) => item.week_index === weekIndex);
  const base = '/agent/plans/' + plan.id + '/weeks/' + weekIndex;
  const data = useApi(async () => {
    const [preview, progress] = await Promise.all([
      request<MatchPreview>(base + '/match-preview'), request<Progress>(base + '/progress'),
    ]);
    return { preview, progress, weekIndex };
  }, [base]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function match(session: NonNullable<typeof week>['sessions'][number], activityId: number | null) {
    if (busy) return;
    setBusy(true);
    setError(null);
    const intent = { action: activityId === null ? 'unmatch' : 'match', plan_id: plan.id,
      session_id: session.id, match_revision: session.match_revision, activity_id: activityId };
    try {
      onPlan(await applyPlanIntent<ActivePlan>(intent));
      data.reload();
    } catch (cause) {
      setError(ApiError.from(cause).message);
    } finally {
      setBusy(false);
    }
  }

  const current = data.data?.weekIndex === weekIndex ? data.data : null;
  return (
    <div className="space-y-2">
      <label>{t('planWeekReview.weekExecute', { v1: ' ' })}
        <select value={weekIndex} disabled={busy} onChange={(event) => {
          setWeekIndex(Number(event.target.value));
          setError(null);
        }}>
          {plan.weeks.map(({ week_index }) => <option key={week_index} value={week_index}>{week_index}</option>)}
        </select>
      </label>
      {error && <p role="alert">{error}</p>}
      {data.error ? <div role="alert">{data.error.message} <button type="button" onClick={data.reload}>{t('common.retry')}</button></div>
        : data.loading || !current ? <p role="status">{t('planWeekReview.loadingMatchesCompletion')}</p>
        : <>
          <p>{t('planWeekReview.completedSessionsAdjustedMissed', { completed_sessions: current.progress.completed_sessions, planned_sessions: current.progress.planned_sessions, adjusted_sessions: current.progress.adjusted_sessions, missed_sessions: current.progress.missed_sessions })}</p>
          <p>{t('planWeekReview.confirmedRunningDistanceKm', { v1: formatDistanceMeters(current.progress.confirmed_running_distance_m) })}</p>
          {current.preview.sessions.map((entry) => {
            const session = week?.sessions.find((s) => s.id === entry.session_id);
            if (!session) return null;
            return <div key={session.id} className="space-y-1">
              <p>{session.session_date} · {entry.status === 'ambiguous' ? t('planWeekReview.multipleCandidatesPleaseChoose') : entry.status === 'unmatched' ? t('planWeekReview.noCandidates') : t('planWeekReview.canBeMatched')}</p>
              {session.matched_activity_id !== null && <p>
                {t('planWeekReview.matched')} <Link to={'/activities/' + session.matched_activity_id}>{t('planWeekReview.viewActivity')}</Link>{' '}
                <button type="button" disabled={busy} onClick={() => void match(session, null)}>{t('planWeekReview.unmatch')}</button>
              </p>}
              <ul>{entry.candidates.map((candidate) => <li key={candidate.activity_id}>
                <Link to={'/activities/' + candidate.activity_id}>{t('planWeekReview.activity', { local_date: candidate.local_date, activity_id: candidate.activity_id })}</Link>
                {t('planWeekReview.score')}{candidate.score}{' '}
                <button type="button" disabled={busy || session.matched_activity_id === candidate.activity_id}
                  onClick={() => void match(session, candidate.activity_id)}>{t('planWeekReview.confirmMatch')}</button>
              </li>)}</ul>
            </div>;
          })}
        </>}
    </div>
  );
}
