import { useState } from 'react';
import PlanConfirmCard from '../features/training/PlanConfirmCard';
import ReviewsCard from '../features/training/ReviewsCard';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { request } from '../api/client';
import Card from '../components/Card';
import EmptyState from '../components/EmptyState';
import PageHeader from '../components/PageHeader';
import Skeleton from '../components/Skeleton';
import StatusBadge from '../components/StatusBadge';
import SavedPlanActions, { PLAN_STATUS_KEYS, type SavedPlan, type SavedPlanStatus } from '../features/agent/SavedPlanActions';
import { useApi } from '../hooks/useApi';
import { useI18n } from '../i18n';
import { formatDistanceMeters, formatDuration, formatPace } from '../lib/format';

type PlanSummary = Pick<SavedPlan, 'id'> & {
  status: SavedPlanStatus;
  title: string;
  start_date: string;
  end_date: string;
};

type PlanDetail = PlanSummary & {
  weeks: (Omit<SavedPlan['weeks'][number], 'sessions'> & {
    week_start: string;
    week_end: string;
    sessions: (SavedPlan['weeks'][number]['sessions'][number] & {
      session_type: string;
      content: string | null;
      target_distance_m: number | null;
      target_duration_s: number | null;
      target_pace_s_per_km: number | null;
      target_hr_zone: string | null;
    })[];
  })[];
};

type PlanPage = { items: PlanSummary[]; next_before_id: number | null };

const STATUS_VARIANT: Record<SavedPlanStatus, 'success' | 'warning' | 'info' | 'neutral'> = {
  draft: 'neutral',
  confirmed: 'info',
  active: 'success',
  completed: 'success',
  archived: 'neutral',
  superseded: 'warning',
};

export function TrainingPlansPage() {
  const { t } = useI18n();
  const [params] = useSearchParams();
  const before = params.get('before');
  const path = '/agent/plans' + (before ? '?before_id=' + encodeURIComponent(before) : '');
  const plans = useApi(() => request<PlanPage>(path), [path]);

  return (
    <div>
      <PlanConfirmCard />
      <ReviewsCard />
      <PageHeader
        eyebrow={t('trainingPlans.eyebrow')}
        title={t('trainingPlans.title')}
        description={t('trainingPlans.description')}
        actions={<Link to="/agent" className="rd-btn rd-btn-primary">{t('trainingPlans.goAgent')}</Link>}
      />
      <Card title={t('trainingPlans.savedPlans')}>
        {plans.loading ? (
          <Skeleton lines={4} ariaLabel={t('trainingPlans.loadingList')} />
        ) : plans.error ? (
          <div className="rounded-panel border border-danger/30 bg-danger-soft p-4">
            <p role="alert" className="text-caption text-danger">
              {t('trainingPlans.loadFailed')} · {plans.error.message}
            </p>
            <button type="button" onClick={plans.reload} className="rd-btn rd-btn-secondary mt-3">
              {t('trainingPlans.retry')}
            </button>
          </div>
        ) : plans.data?.items.length ? (
          <ul className="divide-y divide-line">
            {plans.data.items.map((plan) => (
              <li key={plan.id} className="flex flex-wrap items-start justify-between gap-3 py-3 first:pt-0 last:pb-0">
                <div className="min-w-0">
                  <Link className="text-body font-medium text-ink hover:text-accent" to={'/training-plans/' + plan.id}>
                    {plan.title || t('trainingPlans.untitled')}
                  </Link>
                  <p className="mt-1 text-caption text-ink-muted">
                    {plan.start_date} — {plan.end_date} · {t('trainingPlans.planId', { id: plan.id })}
                  </p>
                </div>
                <StatusBadge variant={STATUS_VARIANT[plan.status]} dot>
                  {t(PLAN_STATUS_KEYS[plan.status])}
                </StatusBadge>
              </li>
            ))}
          </ul>
        ) : (
          <EmptyState
            title={t('trainingPlans.emptyTitle')}
            description={t('trainingPlans.emptyDescription')}
            compact
          />
        )}
        <div className="mt-4 flex flex-wrap gap-4 border-t border-line pt-3 text-caption">
          {before ? <Link to="/training-plans" className="text-accent">{t('trainingPlans.latestPlans')}</Link> : null}
          {!plans.loading && !plans.error && plans.data?.next_before_id != null ? (
            <Link to={'?before=' + plans.data.next_before_id} className="text-accent">
              {t('trainingPlans.olderPlans')}
            </Link>
          ) : null}
        </div>
      </Card>
    </div>
  );
}

function PlanDetailCard({ planId }: { planId: string }) {
  const { t } = useI18n();
  const read = useApi(() => request<PlanDetail>('/agent/plans/' + encodeURIComponent(planId)), [planId]);
  const [updated, setUpdated] = useState<PlanDetail | null>(null);
  const plan = updated ?? read.data;

  if (read.loading) {
    return <Skeleton lines={6} ariaLabel={t('trainingPlans.detailLoading')} />;
  }
  if (read.error) {
    return (
      <div className="rounded-panel border border-danger/30 bg-danger-soft p-4">
        <p role="alert" className="text-caption text-danger">
          {t('trainingPlans.detailFailed')} · {read.error.message}
        </p>
        <button type="button" onClick={read.reload} className="rd-btn rd-btn-secondary mt-3">
          {t('trainingPlans.retry')}
        </button>
      </div>
    );
  }
  if (!plan) return null;

  return (
    <Card
      title={plan.title || t('trainingPlans.untitled')}
      description={t('trainingPlans.dateRange', { start: plan.start_date, end: plan.end_date })}
      actions={
        <StatusBadge variant={STATUS_VARIANT[plan.status]} dot>
          {t(PLAN_STATUS_KEYS[plan.status])}
        </StatusBadge>
      }
    >
      <SavedPlanActions plan={plan} onPlan={setUpdated} />
      <div className="mt-5 space-y-3">
        {plan.weeks.map((week) => (
          <details key={week.week_index} className="rounded-panel border border-line bg-surface-sunken p-3" open>
            <summary className="cursor-pointer text-caption font-medium text-ink">
              {t('trainingPlans.week', { index: week.week_index })} ·{' '}
              {t('trainingPlans.weekRange', { start: week.week_start, end: week.week_end })} ·{' '}
              {t('trainingPlans.sessions', { count: week.sessions.length })}
            </summary>
            <ul className="mt-3 space-y-2">
              {week.sessions.map((session) => (
                <li key={session.id} className="rounded-control border border-line bg-surface px-3 py-2 text-caption">
                  <p className="text-ink">
                    {session.session_date} · {session.session_type}
                  </p>
                  <p className="mt-1 text-[11px] text-ink-muted">
                    {[
                      session.target_distance_m != null ? `${formatDistanceMeters(session.target_distance_m)} km` : null,
                      session.target_duration_s != null ? formatDuration(session.target_duration_s) : null,
                      session.target_pace_s_per_km != null ? `${formatPace(session.target_pace_s_per_km)} /km` : null,
                      session.target_hr_zone,
                      session.content,
                    ].filter(Boolean).join(' · ')}
                  </p>
                </li>
              ))}
            </ul>
          </details>
        ))}
      </div>
    </Card>
  );
}

export function TrainingPlanDetailPage() {
  const { t } = useI18n();
  const { id } = useParams();
  return (
    <div>
      <PageHeader
        eyebrow={t('trainingPlans.eyebrow')}
        title={t('trainingPlans.detailTitle')}
        actions={<Link to="/training-plans" className="rd-btn rd-btn-secondary">{t('trainingPlans.backToPlans')}</Link>}
      />
      {id && /^[1-9][0-9]*$/.test(id) ? (
        <PlanDetailCard key={id} planId={id} />
      ) : (
        <p role="alert" className="rounded-panel border border-danger/30 bg-danger-soft p-4 text-caption text-danger">
          {t('trainingPlans.invalidId')}
        </p>
      )}
    </div>
  );
}
