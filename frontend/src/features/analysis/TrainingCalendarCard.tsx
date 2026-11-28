import { useId, useState } from 'react';
import { Link } from 'react-router-dom';
import { listActivities } from '../../api/activities';
import { getAnalysisFrequency } from '../../api/analysis';
import type { AnalysisQuery, FrequencyDay } from '../../api/types';
import Card from '../../components/Card';
import EmptyState from '../../components/EmptyState';
import Skeleton from '../../components/Skeleton';
import { useApi } from '../../hooks/useApi';
import { formatActivityType, formatDateTimeInTimeZone } from '../../lib/format';
import AnalysisErrorMessage from './AnalysisErrorMessage';
import { useI18n, translate } from '../../i18n';

const PAGE_SIZE = 20;
function weekdays(): string[] {
  return [translate('common.weekdays.mon'), translate('common.weekdays.tue'), translate('common.weekdays.wed'), translate('common.weekdays.thu'), translate('common.weekdays.fri'), translate('common.weekdays.sat'), translate('common.weekdays.sun')];
}

function DayActivities({ day, timezone, activityType, includeSimulated }: {
  day: FrequencyDay; timezone: string; activityType: string | null; includeSimulated: boolean;
}) {
  const { t } = useI18n();
  const [page, setPage] = useState(1);
  const { data, loading, error, reload } = useApi(() => listActivities({
    start: day.start, end: day.end, end_exclusive: true,
    activity_type: activityType ?? undefined, include_simulated: includeSimulated, page, page_size: PAGE_SIZE,
  }), [day.start, day.end, activityType, includeSimulated, page]);
  return (
    <section aria-label={t('trainingCalendarCard.activities', { date: day.date })} className="mt-3 space-y-2">
      <h3 className="text-caption font-medium">{t('trainingCalendarCard.activities', { date: day.date })}</h3>
      {loading ? <div role="status" aria-label={t('trainingCalendarCard.loadingActivitiesDay')}><Skeleton lines={3} /></div>
        : error ? <AnalysisErrorMessage title={t('trainingCalendarCard.failedLoadActivitiesDay')} error={error} onRetry={reload} />
        : !data?.items.length ? <EmptyState title={t('trainingCalendarCard.noMatchingActivitiesDay')} compact />
        : <>
          <ul className="space-y-1 text-caption">
            {data.items.map((activity) => (
              <li key={activity.id}>
                <Link to={'/activities/' + activity.id} className="text-accent underline-offset-2 hover:underline">
                  {activity.title || formatActivityType(activity.activity_type)}
                </Link>
                <span className="ml-2 text-ink-secondary">
                  {formatActivityType(activity.activity_type)} · {formatDateTimeInTimeZone(activity.started_at, timezone)}
                </span>
              </li>
            ))}
          </ul>
        </>}
      {!loading && !error && data && (data.total > 0 || page > 1) && (
        <div className="flex items-center gap-3 text-caption">
          <span>{t('trainingCalendarCard.totalActivities', { total: data.total })}</span>
          {page > 1 && <button type="button" onClick={() => setPage(page - 1)}>{t('activities.prev')}</button>}
          {page * PAGE_SIZE < data.total && <button type="button" onClick={() => setPage(page + 1)}>{t('activities.next')}</button>}
        </div>
      )}
    </section>
  );
}

function MonthGrid({ days, selected, select }: {
  days: FrequencyDay[]; selected: string | null; select: (date: string) => void;
}) {
  const { t } = useI18n();
  const first = new Date(days[0].date.slice(0, 7) + '-01T00:00:00Z');
  const monthOffset = (first.getUTCDay() + 6) % 7;
  return (
    <div className="grid grid-cols-7 gap-1 text-center text-caption">
      {weekdays().map((label) => <span key={label} className="text-ink-secondary">{label}</span>)}
      {days.map((day) => {
        // The server supplies a civil date. UTC here is used only to position it on the calendar.
        const dateNumber = Number(day.date.slice(8));
        const index = monthOffset + dateNumber - 1;
        return (
          <button key={day.date} type="button" style={{ gridColumnStart: index % 7 + 1, gridRowStart: Math.floor(index / 7) + 2 }}
            aria-pressed={selected === day.date} aria-label={t('trainingCalendarCard.activities2', { date: day.date, activity_count: day.activity_count })}
            title={Object.entries(day.activity_types).map(([type, count]) => formatActivityType(type) + ' ' + count).join(' · ')}
            className={day.activity_count
              ? 'rounded-control border border-line bg-accent-soft px-1 py-1 text-ink'
              : 'rounded-control border border-line px-1 py-1 text-ink-secondary'}
            onClick={() => select(day.date)}>
            <span>{dateNumber}</span>
            <span className="block">{day.activity_count || '—'}</span>
          </button>
        );
      })}
    </div>
  );
}

function FrequencyResult({ query, groupBy }: { query: AnalysisQuery; groupBy: 'week' | 'month' }) {
  const { t } = useI18n();
  const id = useId();
  const { data, loading, error, reload } = useApi(() => getAnalysisFrequency({ ...query, group_by: groupBy }),
    [query.range, query.start, query.end, query.as_of, query.include_simulated, groupBy]);
  const [selectedMonth, setMonth] = useState<string | null>(null);
  const [selectedDate, setDate] = useState<string | null>(null);
  if (loading) return <div role="status" aria-label={t('trainingCalendarCard.loadingTrainingCalendar')}><Skeleton lines={5} /></div>;
  if (error) return <AnalysisErrorMessage title={t('trainingCalendarCard.failedLoadTrainingCalendar')} error={error} onRetry={reload} />;
  if (!data?.days.length) return <EmptyState title={t('trainingCalendarCard.noDatesDisplayCurrent')} compact />;
  const months = [...new Set(data.days.map((day) => day.date.slice(0, 7)))];
  const month = (selectedMonth && months.includes(selectedMonth) ? selectedMonth : months.at(-1)) ?? '';
  const days = data.days.filter((day) => day.date.startsWith(month));
  const selected = days.find((day) => day.date === selectedDate);

  return (
    <div className="space-y-3">
      <p className="text-caption text-ink-secondary">
        {t('trainingCalendarCard.trainingDaysActivities', { active_days: data.active_days, activity_count: data.activity_count, timezone: data.timezone })}
      </p>
      {data.buckets.length ? (
        <details>
          <summary className="cursor-pointer text-caption">{t('trainingCalendarCard.viewTrainingDistribution', { v1: groupBy === 'week' ? t('trainingCalendarCard.weekly') : t('trainingCalendarCard.monthly') })}</summary>
          <table className="mt-2 w-full text-left text-caption">
            <thead><tr><th scope="col">{t('trainingCalendarCard.period')}</th><th scope="col">{t('trainingCalendarCard.trainingDays')}</th><th scope="col">{t('distanceDistributionCard.activities')}</th></tr></thead>
            <tbody>{data.buckets.map((bucket) => (
              <tr key={bucket.bucket}><td>{bucket.bucket}</td><td>{bucket.active_days}</td><td>{bucket.activity_count}</td></tr>
            ))}</tbody>
          </table>
        </details>
      ) : <p className="text-caption text-ink-muted">{t('trainingCalendarCard.noTrainingRecordsSelected')}</p>}
      <label htmlFor={id} className="text-caption">{t('trainingCalendarCard.calendarMonth')}</label>{' '}
      <select id={id} value={month} className="rounded-control border border-line bg-surface px-2 py-1 text-caption"
        onChange={(event) => { setMonth(event.target.value); setDate(null); }}>
        {months.map((item) => <option key={item}>{item}</option>)}
      </select>
      <MonthGrid days={days} selected={selectedDate} select={setDate} />
      {selected && (selected.activity_count === 0
        ? <p className="text-caption text-ink-secondary">{t('trainingCalendarCard.noTrainingRecords', { date: selected.date })}</p>
        : <DayActivities key={selected.date} day={selected} timezone={data.timezone}
          activityType={data.activity_type} includeSimulated={data.includes_simulated} />)}
    </div>
  );
}

export default function TrainingCalendarCard({ query }: { query: AnalysisQuery }) {
  const { t } = useI18n();
  const id = useId();
  const [groupBy, setGroupBy] = useState<'week' | 'month'>('week');
  const key = JSON.stringify([query.range, query.start, query.end, query.as_of, query.include_simulated, groupBy]);
  return (
    <Card title={t('trainingCalendarCard.trainingFrequencyCalendar')} description={t('trainingCalendarCard.countedLocalStartDate')}>
      <div className="mb-3 flex items-center gap-2 text-caption">
        <label htmlFor={id}>{t('trainingCalendarCard.frequencyGrouping')}</label>
        <select id={id} className="rounded-control border border-line bg-surface px-2 py-1"
          value={groupBy} onChange={(event) => setGroupBy(event.target.value === 'month' ? 'month' : 'week')}>
          <option value="week">{t('trainingCalendarCard.week')}</option><option value="month">{t('trainingCalendarCard.month')}</option>
        </select>
      </div>
      <FrequencyResult key={key} query={query} groupBy={groupBy} />
    </Card>
  );
}
