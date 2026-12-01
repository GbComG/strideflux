import { useState } from 'react';
import { Link } from 'react-router-dom';
import { ApiError } from '../api/client';
import { decideActivityLink, getLinkCandidates, getLinkHistory } from '../api/activityLinks';
import type { LinkAction, LinkPair, LinkRecord } from '../api/activityLinks';
import Card from '../components/Card';
import PageHeader from '../components/PageHeader';
import { useApi } from '../hooks/useApi';
import { useUserTimeZone } from '../hooks/useUserTimeZone';
import {
  formatActivityType,
  formatDateTimeInTimeZone,
  formatDecimal,
  formatDistanceMeters,
  formatDuration,
  formatSource,
} from '../lib/format';
import { useI18n, translate } from '../i18n';

function actionLabels(): Record<LinkAction, string> {
  return {
    confirm: translate('activityLinksPage.confirmLink'), reject: translate('activityLinksPage.keepSeparate'),
    unlink: translate('activityLinksPage.unlink'), restore: translate('activityLinksPage.restoreLink'),
    switch_primary: translate('activityLinksPage.switchPrimary'),
  };
}
function stateLabels() {
  return {
    linked: translate('activityLinksPage.stateLinked'), rejected: translate('activityLinksPage.stateRejected'),
    unlinked: translate('activityLinksPage.stateUnlinked'),
  };
}
const button = 'rounded-control border border-line-strong px-3 py-1.5 text-caption disabled:opacity-50';

function SourceRecord({ record, link, timeZone }: { record: LinkRecord; link: boolean; timeZone: string }) {
  const { t } = useI18n();
  return (
    <div>
      <strong>{formatSource(record.source_type)}</strong>
      {' · '}
      {link ? <Link className="underline" to={`/activities/${record.activity_id}`}>{t('activityLinksPage.activity', { activity_id: record.activity_id })}</Link>
        : <span>{t('activityLinksPage.activity', { activity_id: record.activity_id })}</span>}
      <p>{formatDateTimeInTimeZone(record.started_at, timeZone)} · {formatActivityType(record.activity_type)} · {formatDistanceMeters(record.distance_m)} km · {formatDuration(record.duration_s)}</p>
    </div>
  );
}

function PairDetails({ pair, timeZone, linked = false }: { pair: LinkPair; timeZone: string; linked?: boolean }) {
  const { t } = useI18n();
  const metrics = pair.evidence;
  return (
    <div className="space-y-2 text-caption">
      <div className="grid gap-3 sm:grid-cols-2">
        <SourceRecord record={pair.target} link timeZone={timeZone} />
        <SourceRecord record={pair.duplicate} link={!linked} timeZone={timeZone} />
      </div>
      <p>{t('activityLinksPage.matchEvidenceStartOffset', { start_delta_s: metrics.start_delta_s, v2: formatDecimal(metrics.distance_ratio * 100, 1), v3: ' · ', v4: formatDecimal(metrics.duration_ratio * 100, 1), v5: formatDecimal(pair.confidence * 100, 0), v6: metrics.gps_start_delta_m !== null ? t('activityLinksPage.gpsStartPointsM', { gps_start_delta_m: metrics.gps_start_delta_m }) : '' })}
      </p>
    </div>
  );
}

export default function ActivityLinksPage() {
  const { t } = useI18n();
  const { timeZone } = useUserTimeZone();
  const [offset, setOffset] = useState(0);
  const [historyOffset, setHistoryOffset] = useState(0);
  const [allEvents, setAllEvents] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const candidates = useApi(() => getLinkCandidates(offset), [offset]);
  const history = useApi(() => getLinkHistory(historyOffset, allEvents), [historyOffset, allEvents]);

  async function apply(pair: LinkPair, action: LinkAction, revision = 0, primary?: number) {
    setBusy(true);
    setMessage(null);
    try {
      await decideActivityLink(pair, action, revision, primary);
      setMessage(t('activityLinksPage.saved', { v1: actionLabels()[action] }));
    } catch (error) {
      setMessage(ApiError.from(error).message);
    } finally {
      setBusy(false);
      candidates.reload();
      history.reload();
    }
  }

  return (
    <div className="space-y-5">
      <PageHeader title={t('activityLinksPage.possibleDuplicateActivities')} description={t('activityLinksPage.onceYouConfirmThey')} />
      {message && <p role="status">{message}</p>}
      <Card title={t('activityLinksPage.review')}>
        {candidates.loading ? <p>{t('activities.loadingCount')}</p> : candidates.error
          ? <button className={button} onClick={candidates.reload}>{t('activityLinksPage.reloadCandidates')}</button>
          : <div className="space-y-4">
            {candidates.data?.items.length === 0 && <p>{t('activityLinksPage.noCandidatesConfirmPage')}</p>}
            {candidates.data?.items.map((pair) => (
              <section key={`${pair.target.activity_id}-${pair.duplicate.activity_id}`} className="space-y-2 border-b border-line pb-3">
                <PairDetails pair={pair} timeZone={timeZone} />
                {pair.ambiguous && <p className="text-caption">{t('activityLinksPage.pleaseCheckWhetherCandidates')}</p>}
                <div className="flex gap-2">
                  <button className={button} disabled={busy} onClick={() => void apply(pair, 'confirm')}>{t('activityLinksPage.confirmLink')}</button>
                  <button className={button} disabled={busy} onClick={() => void apply(pair, 'reject')}>{t('activityLinksPage.keepSeparate')}</button>
                </div>
              </section>
            ))}
          </div>}
        <div className="mt-2 flex gap-2">
          {offset > 0 && <button className={button} onClick={() => setOffset(Math.max(0, offset - 30))}>{t('activities.prev')}</button>}
          {candidates.data?.next_offset != null && <button className={button}
            onClick={() => setOffset(candidates.data?.next_offset ?? 0)}>{t('activities.next')}</button>}
        </div>
      </Card>
      <Card title={t('activityLinksPage.linkedRecords')}>
        <label className="text-caption">
          <input type="checkbox" checked={allEvents} onChange={(e) => { setAllEvents(e.target.checked); setHistoryOffset(0); }} />
          {t('activityLinksPage.showFullActionHistory', { v1: ' ' })}
        </label>
        {history.loading ? <p>{t('activities.loadingCount')}</p> : history.error
          ? <button className={button} onClick={history.reload}>{t('activityLinksPage.reloadRecords')}</button>
          : <div className="space-y-3">
            {history.data?.items.length === 0 && <p>{t('activityLinksPage.noLinkedRecordsYet')}</p>}
            {history.data?.items.map((pair) => {
              const primary = [pair.target, pair.duplicate].find((record) => record.source_id === pair.primary_source_id);
              const other = [pair.target, pair.duplicate].find((record) => record.source_id !== pair.primary_source_id);
              return (
                <section key={pair.revision} className="space-y-2 border-b border-line py-2">
                  <p>{stateLabels()[pair.state]} · {actionLabels()[pair.action]} · {formatDateTimeInTimeZone(pair.created_at, timeZone)}</p>
                  <PairDetails pair={pair} timeZone={timeZone} linked={allEvents || pair.state === 'linked'} />
                  {pair.state === 'linked' && !allEvents && other && <div className="flex flex-wrap gap-2">
                    <span>{t('activityLinksPage.primarySource', { v1: primary ? formatSource(primary.source_type) : '' })}</span>
                    <button className={button} disabled={busy}
                      onClick={() => void apply(pair, 'switch_primary', pair.revision, other.source_id)}>
                      {t('activityLinksPage.makePrimarySource', { v1: formatSource(other.source_type) })}
                    </button>
                    <button className={button} disabled={busy} onClick={() => void apply(pair, 'unlink', pair.revision)}>
                      {t('activityLinksPage.unlink')}
                    </button>
                  </div>}
                  {pair.state === 'unlinked' && !allEvents &&
                    <button className={button} disabled={busy} onClick={() => void apply(pair, 'restore', pair.revision)}>{t('activityLinksPage.restoreLink')}</button>}
                </section>
              );
            })}
          </div>}
        <div className="mt-2 flex gap-2">
          {historyOffset > 0 && <button className={button} onClick={() => setHistoryOffset(Math.max(0, historyOffset - 30))}>{t('activityLinksPage.previousPageRecords')}</button>}
          {history.data?.next_offset != null && <button className={button}
            onClick={() => setHistoryOffset(history.data?.next_offset ?? 0)}>{t('activityLinksPage.nextPageRecords')}</button>}
        </div>
      </Card>
    </div>
  );
}
