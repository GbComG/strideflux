import { Link } from 'react-router-dom';
import { getAnalysisPersonalBest } from '../../api/analysis';
import type { PersonalBestItem, PersonalBestRecord } from '../../api/types';
import Card from '../../components/Card';
import Skeleton from '../../components/Skeleton';
import { useApi } from '../../hooks/useApi';
import {
  formatActivityType,
  formatDateTimeInTimeZone,
  formatDecimal,
  formatPace,
} from '../../lib/format';
import AnalysisErrorMessage from './AnalysisErrorMessage';
import { useI18n, translate } from '../../i18n';

/** 成绩展示：不足 1 小时用 mm:ss，超过 1 小时用 h:mm:ss。 */
export function formatPersonalBestTime(seconds: number): string {
  const safe = Math.max(0, Math.round(seconds));
  const hours = Math.floor(safe / 3600);
  const minutes = Math.floor((safe % 3600) / 60);
  const rest = safe % 60;
  if (hours > 0) return `${hours}:${String(minutes).padStart(2, '0')}:${String(rest).padStart(2, '0')}`;
  return `${minutes}:${String(rest).padStart(2, '0')}`;
}

function basisText(record: PersonalBestRecord): string {
  if (record.basis === 'lap_segment') return translate('personalBestCard.continuousSegment', { lap_index_start: record.lap_index_start, lap_index_end: record.lap_index_end });
  if (record.basis === 'activity_total') return translate('performanceCard.wholeActivityDistance');
  return translate('personalBestCard.convertedAveragePace');
}

function precisionText(record: PersonalBestRecord): string {
  if (record.precision === 'estimate') return translate('personalBestCard.referenceEstimate');
  if (record.precision === 'exact') return translate('personalBestCard.exactDistance');
  return translate('personalBestCard.measuredOverM', { v1: formatDecimal(record.overshoot_m, 0) });
}

function RecordCell({ record, label }: { record: PersonalBestRecord; label?: string }) {
  return (
    <div>
      <p className="font-mono text-body font-semibold text-ink">{formatPersonalBestTime(record.time_s)}</p>
      {label && <p className="text-[11px] text-ink-muted">{label}</p>}
    </div>
  );
}

function DistanceRow({ item, timezone }: { item: PersonalBestItem; timezone: string }) {
  const { t } = useI18n();
  const best = item.best;
  const estimate = item.best_estimate;
  const showEstimate = estimate !== null && (best === null || estimate.time_s < best.time_s - 0.5);
  return (
    <tr className="border-t border-line align-top">
      <th scope="row" className="py-2 pr-3 text-left font-medium">
        {item.label}
        <span className="ml-1 block text-[11px] font-normal text-ink-muted">
          {formatDecimal(item.distance_m / 1000, 2)} km
        </span>
      </th>
      <td className="py-2 pr-3">
        {best ? (
          <RecordCell record={best} />
        ) : (
          <div>
            <p className="text-caption text-ink-muted">{t('performanceCard.noMeasuredResultsYet')}</p>
            {estimate && <p className="text-[11px] text-ink-muted">{t('personalBestCard.referenceConvertedAveragePace', { v1: formatPersonalBestTime(estimate.time_s) })}</p>}
          </div>
        )}
        {showEstimate && best && (
          <p className="mt-1 text-[11px] text-ink-muted">
            {t('personalBestCard.referenceEstimateNotCounted', { v1: formatPersonalBestTime(estimate!.time_s) })}
          </p>
        )}
      </td>
      <td className="py-2 pr-3 font-mono text-caption">{best ? formatPace(best.pace_s_per_km) + ' /km' : '—'}</td>
      <td className="py-2 pr-3 text-caption">
        {best ? (
          <>
            <Link to={'/activities/' + best.activity_id} className="text-accent underline-offset-2 hover:underline">
              {formatDateTimeInTimeZone(best.started_at, timezone)}
            </Link>
            <span className="block text-[11px] text-ink-muted">
              {formatActivityType(best.activity_type)} · {formatDecimal(best.activity_distance_m / 1000, 2)} km
            </span>
          </>
        ) : (
          <span className="text-ink-muted">—</span>
        )}
      </td>
      <td className="py-2 text-[11px] text-ink-secondary">
        {best ? (
          <>
            <span className="block">{basisText(best)}</span>
            <span className="block text-ink-muted">{precisionText(best)}</span>
          </>
        ) : (
          <span className="text-ink-muted">{item.status === 'estimated_only' ? t('personalBestCard.referenceEstimateOnly') : t('personalBestCard.insufficientData')}</span>
        )}
      </td>
    </tr>
  );
}

export default function PersonalBestCard({ asOf }: { asOf: string }) {
  const { t } = useI18n();
  const { data, loading, error, reload } = useApi(
    () => getAnalysisPersonalBest({ scope: 'all', as_of: asOf, include_simulated: false }),
    [asOf],
  );

  return (
    <Card
      title={t('personalBestCard.personalBests')}
      description={t('personalBestCard.allTimeMeasuredResults')}
    >
      {loading ? (
        <Skeleton lines={5} />
      ) : error ? (
        <AnalysisErrorMessage error={error} title={t('personalBestCard.failedLoadPersonalBests')} onRetry={reload} />
      ) : !data ? (
        <p className="text-caption text-ink-muted">{t('thresholdCard.noDataYet')}</p>
      ) : (
        <>
          {data.sample_size === 0 && (
            <p className="mb-2 text-caption text-ink-secondary">
              {t('personalBestCard.noRunningActivitiesFull')}
            </p>
          )}
          <table className="w-full text-left text-caption">
            <caption className="sr-only">{t('personalBestCard.personalBests5k10k')}</caption>
            <thead>
              <tr className="text-[11px] text-ink-muted">
                <th scope="col" className="pb-1 pr-3 font-medium">{t('activityDetail.distance')}</th>
                <th scope="col" className="pb-1 pr-3 font-medium">{t('personalBestCard.result')}</th>
                <th scope="col" className="pb-1 pr-3 font-medium">{t('recent.colPace')}</th>
                <th scope="col" className="pb-1 pr-3 font-medium">{t('nav.activities')}</th>
                <th scope="col" className="pb-1 font-medium">{t('personalBestCard.basis')}</th>
              </tr>
            </thead>
            <tbody>
              {data.items.map((item) => (
                <DistanceRow key={item.distance_key} item={item} timezone={data.timezone} />
              ))}
            </tbody>
          </table>
          <p className="mt-3 text-[11px] leading-relaxed text-ink-muted">
            {t('personalBestCard.measuredDefinitionWholeActivity', { exact_threshold_m: data.tolerance_policy.exact_threshold_m, sample_size: data.sample_size, timezone: data.timezone, v4: ' · ', algorithm_version: data.algorithm_version })}
          </p>
        </>
      )}
    </Card>
  );
}
