import { type FormEvent, useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import Card from '../components/Card';
import DataTable, { type DataTableColumn } from '../components/DataTable';
import EmptyState from '../components/EmptyState';
import PageHeader from '../components/PageHeader';
import Skeleton from '../components/Skeleton';
import StatusBadge from '../components/StatusBadge';
import TimeZoneBadge from '../components/TimeZoneBadge';
import TrackMap from '../charts/TrackMap';
import ActivityStreamCard from '../features/activities/ActivityStreamCard';
import { deleteActivity, getActivity, getActivityLaps, getActivityStreams, patchActivity } from '../api/activities';
import { ApiError } from '../api/client';
import ConfirmDialog from '../components/ConfirmDialog';
import { useApi } from '../hooks/useApi';
import { useUserTimeZone } from '../hooks/useUserTimeZone';
import type { ActivityDetail, ActivityLap, ActivityLaps, ActivityStream } from '../api/types';
import {
  EMPTY_VALUE,
  formatCadence,
  formatDateTimeInTimeZone,
  formatDecimal,
  formatDistanceMeters,
  formatDuration,
  formatHeartRate,
  formatPace,
  formatSource,
  formatStrideMeters,
  formatTrainingEffect,
  formatTrainingLoad,
} from '../lib/format';
import { useI18n, translate, type MessageKey, type TFunction } from '../i18n';

/** COROS 返回的英文枚举按当前语言展示；未知值原样保留，不猜测。 */
function corosEnumLabel(
  value: string | null | undefined,
  group: 'trainingFocus' | 'performance',
  t: TFunction,
): string {
  if (!value) return EMPTY_VALUE;
  const slug = value.trim().toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '');
  const key = `activityDetail.corosValues.${group}.${slug}` as MessageKey;
  const translated = t(key);
  return translated === key ? value : translated;
}

/** 圈数据列：表头在渲染期按当前语言解析。 */
function buildLapColumns(showGarminMetrics: boolean): DataTableColumn<ActivityLap>[] {
  return [
  { key: 'lap_index', header: translate('activityDetail.lapIndex'), render: (lap) => lap.lap_index },
  { key: 'distance_m', header: translate('activityDetail.lapDistance'), align: 'right', render: (lap) => formatDecimal(lap.distance_m, 0) },
  { key: 'duration_s', header: translate('activityDetail.lapDuration'), align: 'right', render: (lap) => formatDuration(lap.duration_s) },
  { key: 'pace', header: translate('activityDetail.lapPace'), align: 'right', render: (lap) => formatPace(lap.avg_pace_s_per_km) },
  { key: 'avg_hr', header: translate('activityDetail.lapAvgHr'), align: 'right', render: (lap) => formatHeartRate(lap.avg_hr) },
  { key: 'max_hr', header: translate('activityDetail.lapMaxHr'), align: 'right', render: (lap) => formatHeartRate(lap.max_hr) },
  ...(showGarminMetrics ? [
    { key: 'avg_cadence_spm', header: translate('activityDetail.avgCadence'), render: (lap: ActivityLap) => withUnit(formatCadence(lap.avg_cadence_spm), ' spm') },
    { key: 'avg_power_w', header: translate('activityDetail.avgPower'), render: (lap: ActivityLap) => withUnit(formatDecimal(lap.avg_power_w, 0), ' W') },
    { key: 'elevation_gain_m', header: translate('activityDetail.ascent'), render: (lap: ActivityLap) => withUnit(formatDecimal(lap.elevation_gain_m, 0), ' m') },
    { key: 'elevation_loss_m', header: translate('activityDetail.descent'), render: (lap: ActivityLap) => withUnit(formatDecimal(lap.elevation_loss_m, 0), ' m') },
  ] : []),
  ];
}

/** 活动详情：只读字段 + 标题/备注编辑与软删除（PATCH / DELETE 已实现）。 */
export default function ActivityDetailPage() {
  const { t } = useI18n();
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const timeZoneState = useUserTimeZone();
  const timeZoneReady = timeZoneState.status !== 'loading';
  const { data, error, loading, reload } = useApi<ActivityDetail>(
    () => getActivity(id ?? ''),
    [id],
  );
  // GPS 采样流：后端已抽稀（默认 500 点），前端不插值、不重采样。
  const streamState = useApi<ActivityStream>(
    () => getActivityStreams(id ?? '', { type: 'gps', max_points: 500 }),
    [id],
  );
  // 逐点心率 / 配速：单位按 docs/02 归一（bpm、秒每公里）。
  const hrStreamState = useApi<ActivityStream>(
    () => getActivityStreams(id ?? '', { type: 'hr', max_points: 500 }),
    [id],
  );
  const paceStreamState = useApi<ActivityStream>(
    () => getActivityStreams(id ?? '', { type: 'pace', max_points: 500 }),
    [id],
  );

  const [editing, setEditing] = useState(false);
  const [titleDraft, setTitleDraft] = useState('');
  const [noteDraft, setNoteDraft] = useState('');
  const [saving, setSaving] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [actionError, setActionError] = useState<string>('');

  // 详情刷新后把草稿同步成后端值，避免编辑态展示旧文本。
  useEffect(() => {
    if (!data) return;
    setTitleDraft(data.title ?? '');
    setNoteDraft(data.note ?? '');
  }, [data]);

  const handleSave = async (event: FormEvent) => {
    event.preventDefault();
    if (!id) return;
    setSaving(true);
    setActionError('');
    try {
      await patchActivity(id, {
        title: titleDraft.trim() || null,
        note: noteDraft.trim() || null,
      });
      setEditing(false);
      reload();
    } catch (cause) {
      setActionError(ApiError.from(cause).message);
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async () => {
    if (!id) return;
    setDeleting(true);
    setActionError('');
    try {
      await deleteActivity(id);
      navigate('/activities');
    } catch (cause) {
      setActionError(ApiError.from(cause).message);
      setDeleting(false);
      setConfirmOpen(false);
    }
  };

  return (
    <div>
      <PageHeader
        title={t('activityDetailPage.detailTitle', { v1: id ?? '—' })}
        description={t('activityDetail.description')}
        actions={
          <>
            <TimeZoneBadge
              timeZone={timeZoneState.timeZone}
              fallback={timeZoneState.fallback}
              loading={!timeZoneReady}
              error={timeZoneState.error}
            />
            <Link
              to="/activities"
              className="rounded-control border border-line px-3 py-1.5 text-caption text-ink-secondary transition-colors hover:text-ink"
            >
              {t('activityDetail.backToList')}
            </Link>
          </>
        }
      />

      {loading ? (
        <Card title={t('activityDetail.basicInfo')}>
          <Skeleton lines={6} />
        </Card>
      ) : error ? (
        <Card title={t('activityDetail.basicInfo')}>
          <div className="rounded-panel border border-danger/30 bg-danger-soft p-4">
            <p className="text-body font-medium text-danger">{t('activityDetail.loadFailed')}</p>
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
        </Card>
      ) : !data ? (
        <Card title={t('activityDetail.basicInfo')}>
          <EmptyState title={t('activityDetail.noDataTitle')} description={t('activityDetail.noDataDescription')} compact />
        </Card>
      ) : (
        <div className="space-y-5">
          <Card
            title={t('activityDetail.basicInfo')}
            description={`${data.title || t('common.unnamedActivity')} · ${data.activity_type}`}
            actions={
              editing ? null : (
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => setEditing(true)}
                    className="rounded-control border border-line px-3 py-1.5 text-caption text-ink-secondary hover:text-ink"
                  >
                    {t('common.edit')}
                  </button>
                  <button
                    type="button"
                    disabled={deleting}
                    onClick={() => setConfirmOpen(true)}
                    className="rounded-control border border-danger/30 px-3 py-1.5 text-caption text-danger disabled:opacity-50"
                  >
                    {deleting ? t('common.deleting') : t('common.delete')}
                  </button>
                </div>
              )
            }
          >
            {actionError ? (
              <p className="mb-3 rounded-control border border-danger/20 bg-danger-soft px-3 py-2 text-caption text-danger">
                {actionError}
              </p>
            ) : null}

            {editing ? (
              <form onSubmit={handleSave} className="mb-4 rounded-control border border-line bg-surface-sunken p-3">
                <label className="block text-caption text-ink-secondary" htmlFor="activity-title">
                  {t('activityDetail.titleLabel')}
                </label>
                <input
                  id="activity-title"
                  value={titleDraft}
                  maxLength={128}
                  onChange={(event) => setTitleDraft(event.target.value)}
                  className="mt-1 w-full rounded-control border border-line bg-surface px-3 py-1.5 text-caption text-ink"
                />
                <label className="mt-3 block text-caption text-ink-secondary" htmlFor="activity-note">
                  {t('activityDetail.noteLabel')}
                </label>
                <textarea
                  id="activity-note"
                  value={noteDraft}
                  rows={3}
                  onChange={(event) => setNoteDraft(event.target.value)}
                  className="mt-1 w-full rounded-control border border-line bg-surface px-3 py-1.5 text-caption text-ink"
                />
                <div className="mt-3 flex items-center gap-2">
                  <button
                    type="submit"
                    disabled={saving}
                    className="rounded-control bg-accent px-3 py-1.5 text-caption font-medium text-on-accent disabled:opacity-50"
                  >
                    {saving ? t('common.saving') : t('common.save')}
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setEditing(false);
                      setTitleDraft(data.title ?? '');
                      setNoteDraft(data.note ?? '');
                    }}
                    className="rounded-control border border-line px-3 py-1.5 text-caption text-ink-secondary"
                  >
                    {t('common.cancel')}
                  </button>
                  <span className="text-[11px] text-ink-muted">{t('activityDetail.editNote')}</span>
                </div>
              </form>
            ) : null}
            <dl className="grid grid-cols-2 gap-4 text-caption sm:grid-cols-4">
              <Field
                label={t('activityDetail.startTime', { timeZone: timeZoneState.timeZone })}
                value={timeZoneReady ? formatDateTimeInTimeZone(data.started_at, timeZoneState.timeZone) : EMPTY_VALUE}
              />
              <Field label={t('activityDetail.distance')} value={`${formatDistanceMeters(data.distance_m)} km`} />
              <Field label={t('activityDetail.elapsed')} value={formatDuration(data.duration_s)} />
              <Field label={t('activityDetail.moving')} value={formatDuration(data.moving_duration_s)} />
              <Field
                label={t('activityDetail.movingAvgPace')}
                value={
                  data.moving_avg_pace_s_per_km == null
                    ? EMPTY_VALUE
                    : `${formatPace(data.moving_avg_pace_s_per_km)} /km`
                }
              />
              <Field label={t('activities.colPace')} value={withUnit(formatPace(data.avg_pace_s_per_km), ' /km')} />
              <Field label={t('activityDetail.bestPace')} value={withUnit(formatPace(data.best_pace_s_per_km), ' /km')} />
              <Field label={t('dashboard.avgHr')} value={withUnit(formatHeartRate(data.avg_hr), ' bpm')} />
              <Field label={t('activityDetail.maxHr')} value={withUnit(formatHeartRate(data.max_hr), ' bpm')} />
              <Field label={t('activityDetail.avgCadence')} value={withUnit(formatCadence(data.avg_cadence_spm), ' spm')} />
              <Field label={t('activityDetail.avgStride')} value={withUnit(formatStrideMeters(data.avg_stride_m), ' m')} />
              <Field label={t('activityDetail.avgPower')} value={withUnit(formatDecimal(data.avg_power_w, 0), ' W')} />
              <Field
                label={data.training_load_source
                  ? `${t('activityDetail.trainingLoad')} · ${formatSource(data.training_load_source)}`
                  : t('activityDetail.trainingLoad')}
                value={formatTrainingLoad(data.training_load)}
              />
              <Field label={t('activityDetail.aerobicTE')} value={formatTrainingEffect(data.aerobic_te)} />
              <Field label={t('activityDetail.anaerobicTE')} value={formatTrainingEffect(data.anaerobic_te)} />
              <Field label={t('activityDetail.trainingFocus')} value={corosEnumLabel(data.training_focus, 'trainingFocus', t)} />
              <Field label={t('activityDetail.performance')} value={corosEnumLabel(data.performance, 'performance', t)} />
              <Field label={t('activityDetail.ascent')} value={data.elevation_gain_m === null ? '—' : `${data.elevation_gain_m} m`} />
              <Field label={t('activityDetail.descent')} value={data.elevation_loss_m === null ? '—' : `${data.elevation_loss_m} m`} />
              <Field label={t('activityDetail.calories')} value={data.calories === null ? '—' : `${data.calories} kcal`} />
              <Field label={t('recent.colSource')} value={data.sources.length ? data.sources.map(formatSource).join(' / ') : '—'} />
              <Field label={t('activityDetail.simulated')} value={data.is_simulated ? t('common.yes') : t('common.no')} />
            </dl>
            {!editing && data.note ? (
              <div className="mt-4 border-t border-line pt-3">
                <p className="text-ink-muted">{t('activityDetail.noteLabel')}</p>
                <p className="mt-1 whitespace-pre-wrap text-body text-ink">{data.note}</p>
              </div>
            ) : null}
            <div className="mt-4 flex flex-wrap gap-2 border-t border-line pt-3">
              {data.available_fields.map((field) => (
                <StatusBadge key={field} variant="success">
                  {field}
                </StatusBadge>
              ))}
              {data.missing_fields.map((field) => (
                <StatusBadge key={field} variant="neutral">
                  {t('activityDetail.missingField', { field })}
                </StatusBadge>
              ))}
            </div>
          </Card>

          {data.id === Number(id) ? <ActivityLapsCard activityId={data.id} key={data.id} /> : null}

          <Card title={t('activityDetail.hrZonesTitle')} description={t('activityDetailPage.hrZonesNote')}
            padding="none"
          >
            {data.hr_zones?.length ? (
              <table className="w-full text-body">
                <thead>
                  <tr className="border-b border-line bg-surface-sunken text-caption text-ink-secondary">
                    <th scope="col" className="px-5 py-2.5 text-left font-medium">{t('activityDetail.zone')}</th>
                    <th scope="col" className="px-5 py-2.5 text-right font-medium">{t('activityDetail.lowerBpm')}</th>
                    <th scope="col" className="px-5 py-2.5 text-right font-medium">{t('activityDetail.upperBpm')}</th>
                  </tr>
                </thead>
                <tbody>
                  {data.hr_zones.map((zone) => (
                    <tr key={zone.zone} className="border-b border-line/70 last:border-b-0">
                      <td className="px-5 py-3 text-ink">{zone.zone}</td>
                      <td className="px-5 py-3 text-right tabular text-ink">{zone.lower_bpm}</td>
                      <td className="px-5 py-3 text-right tabular text-ink">{zone.upper_bpm}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <div className="p-5">
                <EmptyState
                  title={t('activityDetail.hrZonesEmptyTitle')}
                  description={t('activityDetail.hrZonesEmptyDescription')}
                  compact
                />
              </div>
            )}
          </Card>

          <Card
            title={t('activityDetail.trackTitle')}
            description={t('activityDetail.trackDescription')}
            actions={
              streamState.data && streamState.data.original_points > 0 ? (
                <button
                  type="button"
                  onClick={streamState.reload}
                  className="rounded-control border border-line px-3 py-1.5 text-caption text-ink-secondary hover:text-ink"
                >
                  {t('activityDetail.refreshTrack')}
                </button>
              ) : null
            }
          >
            {streamState.loading ? (
              <Skeleton lines={5} />
            ) : streamState.error ? (
              <div className="rounded-panel border border-danger/30 bg-danger-soft p-4">
                <p className="text-body font-medium text-danger">{t('activityDetail.trackFailed')}</p>
                <p className="mt-1 text-caption text-ink-secondary">
                  {streamState.error.code} · {streamState.error.message}
                </p>
                <button
                  type="button"
                  onClick={streamState.reload}
                  className="mt-3 rounded-control border border-line-strong bg-surface px-3 py-1.5 text-caption text-ink"
                >
                  {t('common.retry')}
                </button>
              </div>
            ) : streamState.data && streamState.data.original_points > 0 ? (
              <>
                <TrackMap points={streamState.data.points} height={300} />
                <p className="mt-2 text-[11px] text-ink-muted">
                  {t('activityDetailPage.trackCaption', { length: streamState.data.points.length, original_points: streamState.data.original_points, v3: streamState.data.sampled ? t('activityDetail.sampledSuffix') : '' })}
                </p>
              </>
            ) : (
              <EmptyState
                title={t('activityDetail.noGpsTitle')}
                description={t('activityDetail.noGpsDescription')}
                hint={t('activityDetail.noGpsHint')}
                compact
              />
            )}
          </Card>

          <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
            <ActivityStreamCard
              kind="hr"
              title={t('activityDetail.hrCurve')}
              description={t('activityDetail.hrCurveDescription')}
              data={hrStreamState.loading || hrStreamState.error ? null : hrStreamState.data}
              loading={hrStreamState.loading}
              error={hrStreamState.error}
              onRetry={hrStreamState.reload}
            />
            <ActivityStreamCard
              kind="pace"
              title={t('activityDetail.paceCurve')}
              description={t('activityDetail.paceCurveDescription')}
              data={paceStreamState.loading || paceStreamState.error ? null : paceStreamState.data}
              loading={paceStreamState.loading}
              error={paceStreamState.error}
              onRetry={paceStreamState.reload}
            />
          </div>
        </div>
      )}
      <ConfirmDialog
        open={confirmOpen}
        destructive
        busy={deleting}
        title={t('activityDetail.confirmDeleteTitle', { id: id ?? '—' })}
        description={t('activityDetail.confirmDeleteBody')}
        confirmLabel={deleting ? t('common.deleting') : t('common.delete')}
        onConfirm={() => void handleDelete()}
        onCancel={() => setConfirmOpen(false)}
      />
    </div>
  );
}

function ActivityLapsCard({ activityId }: { activityId: number }) {
  const { t } = useI18n();
  const { data, loading, error, reload } = useApi<ActivityLaps>(() => getActivityLaps(activityId), [activityId]);
  const [selectedGroup, setSelectedGroup] = useState<string | null>(null);
  const groups = data?.groups ?? {};
  const groupNames = Object.keys(groups);
  const activeGroup =
    selectedGroup && Object.hasOwn(groups, selectedGroup) ? selectedGroup : data?.primary_group ?? groupNames[0] ?? null;
  const rows = activeGroup && groups[activeGroup]?.items ? groups[activeGroup].items : data?.items ?? [];
  const showGarminMetrics = !activeGroup && rows.some((lap) => 'elevation_gain_m' in lap);

  const groupLabel = (name: string): string => {
    if (name === 'full') return t('activityDetail.lapGroupNames.full');
    if (name === '1000m') return t('activityDetail.lapGroupNames.m1000');
    if (name === '400m') return t('activityDetail.lapGroupNames.m400');
    return name;
  };

  return (
    <Card title={t('activityDetail.lapsTitle')} description={groupNames.length > 0 ? t('activityDetail.lapGroupNote') : undefined} padding="none">
      {error ? (
        <div className="p-4">
          <p className="text-caption text-danger" role="alert">{t('activityDetail.lapsFailed', { message: error.message })}</p>
          <button
            type="button"
            onClick={reload}
            className="mt-2 rounded-control border border-line px-3 py-1.5 text-caption text-ink-secondary hover:text-ink"
          >
            {t('activityDetail.retryLaps')}
          </button>
        </div>
      ) : (
        <>
          {groupNames.length > 1 ? (
            <div className="flex flex-wrap items-center gap-2 border-b border-line px-5 py-3">
              <span className="text-caption text-ink-muted">{t('activityDetail.lapGroup')}</span>
              <div className="flex flex-wrap gap-1" role="group" aria-label={t('activityDetail.lapGroup')}>
                {groupNames.map((name) => (
                  <button
                    key={name}
                    type="button"
                    aria-pressed={activeGroup === name}
                    onClick={() => setSelectedGroup(name)}
                    className={`rounded-control border px-2.5 py-1 text-caption transition-colors ${
                      activeGroup === name
                        ? 'border-accent/50 bg-accent-soft text-ink'
                        : 'border-line text-ink-secondary hover:text-ink'
                    }`}
                  >
                    {groupLabel(name)}
                    <span className="ml-1 text-[11px] text-ink-muted">
                      {t('activityDetail.lapCount', { count: groups[name].lap_count })}
                    </span>
                  </button>
                ))}
              </div>
            </div>
          ) : null}
          <DataTable
            columns={buildLapColumns(showGarminMetrics)}
            rows={rows}
            rowKey={(lap) => lap.lap_index}
            loading={loading}
            empty={<EmptyState title={t('activityDetail.lapsEmpty')} compact />}
          />
        </>
      )}
    </Card>
  );
}

function withUnit(value: string, unit: string): string {
  return value === EMPTY_VALUE ? value : `${value}${unit}`;
}

function Field({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <dt className="text-ink-muted">{label}</dt>
      <dd className="mt-1 tabular text-ink">{value}</dd>
    </div>
  );
}
