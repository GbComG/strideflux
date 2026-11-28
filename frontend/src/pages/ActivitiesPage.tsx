import { type FormEvent, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import PageHeader from '../components/PageHeader';
import Card from '../components/Card';
import DataTable from '../components/DataTable';
import EmptyState from '../components/EmptyState';
import TimeZoneBadge from '../components/TimeZoneBadge';
import type { DataTableColumn } from '../components/DataTable';
import { listActivities } from '../api/activities';
import { useApi } from '../hooks/useApi';
import { useUserTimeZone } from '../hooks/useUserTimeZone';
import type { Activity, ActivityPage } from '../api/types';
import {
  EMPTY_VALUE,
  formatDateTimeInTimeZone,
  formatDistanceMeters,
  formatDuration,
  formatHeartRate,
  formatPace,
  formatSource,
} from '../lib/format';
import { useI18n, translate } from '../i18n';

/** 活动列表：分页 + 关键字搜索 + 类型筛选（后端 activity_type / q 参数），不做前端过滤。 */
const ACTIVITY_TYPE_OPTIONS = [
  { value: 'running', label: 'activityTypes.running' },
  { value: 'trail_running', label: 'activityTypes.trailRunning' },
  { value: 'treadmill_running', label: 'activityTypes.treadmillRunning' },
  { value: 'cycling', label: 'activityTypes.cycling' },
  { value: 'swimming', label: 'activityTypes.swimming' },
  { value: 'walking', label: 'activityTypes.walking' },
  { value: 'hiking', label: 'activityTypes.hiking' },
  { value: 'strength_training', label: 'activityTypes.strengthTraining' },
  { value: 'other', label: 'activityTypes.other' },
] as const;

/** 非负数值解析；空串返回 undefined，非法输入返回 undefined（不下发 0 或 NaN） */
function nonNegativeNumber(value: string): number | undefined {
  const trimmed = value.trim();
  if (!trimmed) return undefined;
  const parsed = Number(trimmed);
  return Number.isFinite(parsed) && parsed >= 0 ? parsed : undefined;
}

function buildColumns(timeZone: string, timeZoneReady: boolean): DataTableColumn<Activity>[] {
  return [
    {
      key: 'started_at',
      header: translate('activities.colStart'),
      render: (row) => (
        <span className="tabular text-ink-secondary">
          {timeZoneReady ? formatDateTimeInTimeZone(row.started_at, timeZone) : EMPTY_VALUE}
        </span>
      ),
    },
    {
      key: 'title',
      header: translate('nav.activities'),
      render: (row) => (
        <div>
          <p className="text-ink">{row.title || translate('common.unnamedActivity')}</p>
          <p className="mt-0.5 text-[11px] text-ink-muted">{row.activity_type}</p>
        </div>
      ),
    },
    {
      key: 'distance_m',
      header: translate('activities.colDistance'),
      align: 'right',
      render: (row) => <span className="tabular text-ink">{formatDistanceMeters(row.distance_m)}</span>,
    },
    {
      key: 'duration_s',
      header: translate('activities.colDuration'),
      align: 'right',
      render: (row) => <span className="tabular text-ink">{formatDuration(row.duration_s)}</span>,
    },
    {
      key: 'avg_pace_s_per_km',
      header: translate('activities.colPace'),
      align: 'right',
      render: (row) => <span className="tabular text-ink">{formatPace(row.avg_pace_s_per_km)}</span>,
    },
    {
      key: 'avg_hr',
      header: translate('dashboard.avgHr'),
      align: 'right',
      render: (row) => <span className="tabular text-ink">{formatHeartRate(row.avg_hr)}</span>,
    },
    {
      key: 'sources',
      header: translate('recent.colSource'),
      render: (row) => (
        <span className="text-caption text-ink-secondary">
          {row.sources.length ? row.sources.map(formatSource).join(' / ') : '—'}
        </span>
      ),
    },
  ];
}

export default function ActivitiesPage() {
  const { t, locale } = useI18n();
  const navigate = useNavigate();
  const timeZoneState = useUserTimeZone();
  const timeZoneReady = timeZoneState.status !== 'loading';
  const columns = useMemo(
    () => buildColumns(timeZoneState.timeZone, timeZoneReady),
    [timeZoneState.timeZone, timeZoneReady, locale],
  );

  const PAGE_SIZE = 20;
  const [page, setPage] = useState(1);
  const [query, setQuery] = useState('');
  const [searchInput, setSearchInput] = useState('');
  const [typeFilter, setTypeFilter] = useState('');
  const [daysFilter, setDaysFilter] = useState('');
  const [distMinKm, setDistMinKm] = useState('');
  const [distMaxKm, setDistMaxKm] = useState('');
  const [hrMin, setHrMin] = useState('');
  const [hrMax, setHrMax] = useState('');
  const [includeSimulated, setIncludeSimulated] = useState(false);

  const start = daysFilter
    ? new Date(Date.now() - Number(daysFilter) * 24 * 3600 * 1000).toISOString()
    : undefined;

  // 距离前端按 km 输入、后端按米过滤；心率直接 bpm。空串/非法值省略，不下发 0。
  const distMin = nonNegativeNumber(distMinKm);
  const distMax = nonNegativeNumber(distMaxKm);
  const heartMin = nonNegativeNumber(hrMin);
  const heartMax = nonNegativeNumber(hrMax);
  const distRangeInvalid = distMin !== undefined && distMax !== undefined && distMin > distMax;
  const hrRangeInvalid = heartMin !== undefined && heartMax !== undefined && heartMin > heartMax;

  const { data, error, loading, reload } = useApi<ActivityPage>(
    () =>
      listActivities({
        page,
        page_size: PAGE_SIZE,
        q: query || undefined,
        activity_type: typeFilter || undefined,
        start,
        distance_min:
          distMin !== undefined && !distRangeInvalid ? Math.round(distMin * 1000) : undefined,
        distance_max:
          distMax !== undefined && !distRangeInvalid ? Math.round(distMax * 1000) : undefined,
        hr_min: heartMin !== undefined && !hrRangeInvalid ? Math.round(heartMin) : undefined,
        hr_max: heartMax !== undefined && !hrRangeInvalid ? Math.round(heartMax) : undefined,
        include_simulated: includeSimulated || undefined,
      }),
    [page, query, typeFilter, daysFilter, distMinKm, distMaxKm, hrMin, hrMax, includeSimulated],
  );

  const total = data?.total ?? 0;
  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const hasFilter = Boolean(
    query || typeFilter || daysFilter || distMinKm || distMaxKm || hrMin || hrMax || includeSimulated,
  );

  const handleSearch = (event: FormEvent) => {
    event.preventDefault();
    setPage(1);
    setQuery(searchInput.trim());
  };

  return (
    <div>
      <PageHeader
        title={t('nav.activities')}
        description={t('activities.description')}
        actions={
          <TimeZoneBadge
            timeZone={timeZoneState.timeZone}
            fallback={timeZoneState.fallback}
            loading={!timeZoneReady}
            error={timeZoneState.error}
          />
        }
      />

      <Card
        title={t('activities.listTitle')}
        description={t('activities.listDescription')}
        padding="none"
        actions={<span className="font-mono text-[11px] text-ink-muted">/api/v1/activities</span>}
      >
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line px-4 py-3">
          <div className="flex flex-wrap items-center gap-2">
            <form onSubmit={handleSearch} className="flex items-center gap-2">
              <input
                type="search"
                value={searchInput}
                onChange={(event) => setSearchInput(event.target.value)}
                placeholder={t('activities.searchPlaceholder')}
                aria-label={t('activities.searchAria')}
                className="w-52 rounded-control border border-line bg-surface px-3 py-1.5 text-caption text-ink placeholder:text-ink-muted"
              />
              <button
                type="submit"
                className="rounded-control border border-line bg-surface px-3 py-1.5 text-caption text-ink-secondary hover:text-ink"
              >
                {t('activities.search')}
              </button>
            </form>
            <label className="text-[11px] text-ink-muted" htmlFor="activity-type-filter">
              {t('activities.type')}
            </label>
            <select
              id="activity-type-filter"
              value={typeFilter}
              onChange={(event) => {
                setTypeFilter(event.target.value);
                setPage(1);
              }}
              className="rounded-control border border-line bg-surface px-2 py-1.5 text-caption text-ink"
            >
              <option value="">{t('activities.all')}</option>
              {ACTIVITY_TYPE_OPTIONS.map((item) => (
                <option key={item.value} value={item.value}>
                  {t(item.label)}
                </option>
              ))}
            </select>
            <label className="text-[11px] text-ink-muted" htmlFor="activity-days-filter">
              {t('recent.colTime')}
            </label>
            <select
              id="activity-days-filter"
              value={daysFilter}
              onChange={(event) => {
                setDaysFilter(event.target.value);
                setPage(1);
              }}
              className="rounded-control border border-line bg-surface px-2 py-1.5 text-caption text-ink"
            >
              <option value="">{t('activities.all')}</option>
              <option value="7">{t('activities.last7')}</option>
              <option value="30">{t('activities.last30')}</option>
              <option value="90">{t('activities.last90')}</option>
            </select>
            {hasFilter ? (
              <button
                type="button"
                onClick={() => {
                  setSearchInput('');
                  setQuery('');
                  setTypeFilter('');
                  setDaysFilter('');
                  setDistMinKm('');
                  setDistMaxKm('');
                  setHrMin('');
                  setHrMax('');
                  setIncludeSimulated(false);
                  setPage(1);
                }}
                className="text-caption text-ink-muted hover:text-ink"
              >
                {t('activities.clearFilters')}
              </button>
            ) : null}
          </div>

          <div className="flex flex-wrap items-center gap-2 border-t border-line px-4 py-2.5 text-caption">
            <span className="text-[11px] text-ink-muted">{t('recent.colDistance')}</span>
            <input
              aria-label={t('activities.distanceMin')}
              inputMode="decimal"
              value={distMinKm}
              placeholder="≥"
              onChange={(event) => {
                setDistMinKm(event.target.value);
                setPage(1);
              }}
              className="w-20 rounded-control border border-line bg-surface px-2 py-1 text-caption text-ink placeholder:text-ink-muted"
            />
            <span className="text-ink-muted">–</span>
            <input
              aria-label={t('activities.distanceMax')}
              inputMode="decimal"
              value={distMaxKm}
              placeholder="≤"
              onChange={(event) => {
                setDistMaxKm(event.target.value);
                setPage(1);
              }}
              className="w-20 rounded-control border border-line bg-surface px-2 py-1 text-caption text-ink placeholder:text-ink-muted"
            />
            <span className="ml-2 text-[11px] text-ink-muted">{t('activities.hrBpm')}</span>
            <input
              aria-label={t('activities.hrMin')}
              inputMode="numeric"
              value={hrMin}
              placeholder="≥"
              onChange={(event) => {
                setHrMin(event.target.value);
                setPage(1);
              }}
              className="w-20 rounded-control border border-line bg-surface px-2 py-1 text-caption text-ink placeholder:text-ink-muted"
            />
            <span className="text-ink-muted">–</span>
            <input
              aria-label={t('activities.hrMax')}
              inputMode="numeric"
              value={hrMax}
              placeholder="≤"
              onChange={(event) => {
                setHrMax(event.target.value);
                setPage(1);
              }}
              className="w-20 rounded-control border border-line bg-surface px-2 py-1 text-caption text-ink placeholder:text-ink-muted"
            />
            {distRangeInvalid ? (
              <span className="text-[11px] text-danger">{t('activities.distanceInvalid')}</span>
            ) : null}
            {hrRangeInvalid ? (
              <span className="text-[11px] text-danger">{t('activities.hrInvalid')}</span>
            ) : null}
            <label className="ml-2 flex items-center gap-1.5 text-[11px] text-ink-muted">
              <input
                type="checkbox"
                checked={includeSimulated}
                onChange={(event) => {
                  setIncludeSimulated(event.target.checked);
                  setPage(1);
                }}
              />
              {t('activities.includeSimulated')}
            </label>
          </div>
          <p className="text-[11px] text-ink-muted">
            {loading ? t('activities.loadingCount') : t('activities.countLine', { total, page, pages: totalPages })}
          </p>
        </div>

        {error ? (
          <div className="p-4">
            <div className="rounded-panel border border-danger/30 bg-danger-soft p-4">
              <p className="text-body font-medium text-danger">{t('activities.loadFailed')}</p>
              <p className="mt-1 text-caption text-ink-secondary">
                {error.code} · {error.message}
              </p>
              <button
                type="button"
                onClick={reload}
                className="mt-3 rounded-control border border-line-strong bg-surface px-3 py-1.5 text-caption text-ink"
              >
                {t('common.retry')}
              </button>
            </div>
          </div>
        ) : (
          <DataTable<Activity>
            columns={columns}
            rows={data?.items ?? []}
            rowKey={(row) => row.id}
            loading={loading}
            onRowClick={(row) => navigate(`/activities/${row.id}`)}
            empty={
              <EmptyState
                title={hasFilter ? t('activities.emptyFilteredTitle') : t('activities.emptyTitle')}
                description={
                  hasFilter
                    ? t('activities.emptyFilteredDescription')
                    : t('activities.emptyDescription')
                }
                compact
              />
            }
          />
        )}

        {!error && total > PAGE_SIZE ? (
          <div className="flex items-center justify-end gap-2 border-t border-line px-4 py-3">
            <button
              type="button"
              disabled={page <= 1 || loading}
              onClick={() => setPage((current) => Math.max(1, current - 1))}
              className="rounded-control border border-line bg-surface px-3 py-1.5 text-caption text-ink-secondary disabled:cursor-not-allowed disabled:opacity-40"
            >
              {t('activities.prev')}
            </button>
            <button
              type="button"
              disabled={page >= totalPages || loading}
              onClick={() => setPage((current) => current + 1)}
              className="rounded-control border border-line bg-surface px-3 py-1.5 text-caption text-ink-secondary disabled:cursor-not-allowed disabled:opacity-40"
            >
              {t('activities.next')}
            </button>
          </div>
        ) : null}
      </Card>
    </div>
  );
}
