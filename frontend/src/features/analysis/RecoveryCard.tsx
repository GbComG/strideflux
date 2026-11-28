import { getAnalysisRecovery } from '../../api/analysis';
import type { AnalysisQuery, RecoveryAnalysis, RecoveryObservation } from '../../api/types';
import Card from '../../components/Card';
import Skeleton from '../../components/Skeleton';
import { useApi } from '../../hooks/useApi';
import AnalysisErrorMessage from './AnalysisErrorMessage';
import { useI18n, translate } from '../../i18n';
import { formatDateTimeInTimeZone, formatSource } from '../../lib/format';

function fieldLabels(): Record<string, string> {
  return {
    resting_hr: translate('recoveryCard.restingHeartRate'),
    hrv_rmssd_ms: translate('analysisLib.hrvRmssd'),
    hrv_nightly_ms: 'HRV',
    hrv_status: translate('recoveryCard.hrvStatus'),
    sleep_total_s: translate('recoveryCard.sleepDuration'),
    sleep_score: translate('recoveryCard.sleepScore'),
    sleep_efficiency: translate('recoveryCard.sleepEfficiency'),
    training_readiness: translate('recoveryCard.trainingReadiness'),
    recovery_time_s: translate('recoveryCard.recoveryTime'),
    spo2_pct: translate('recoveryCard.bloodOxygen'),
    respiration_brpm: translate('recoveryCard.respirationRate'),
    stress_avg: translate('recoveryCard.averageStress'),
  };
}

function value(value: number | string | null, suffix = ''): string {
  return value === null || value === '' ? '—' : `${value}${suffix}`;
}

function sleepDuration(seconds: number | null): string {
  if (seconds === null) return '—';
  const totalMinutes = Math.round(seconds / 60);
  const hours = Math.floor(totalMinutes / 60);
  const minutes = totalMinutes % 60;
  return `${hours}h ${minutes}m`;
}

function sourceLabel(source: string): string {
  return formatSource({ garmin: 'garmin_mcp', coros: 'coros_mcp' }[source] ?? source);
}

function Table({ rows, timeZone }: { rows: RecoveryObservation[]; timeZone: string }) {
  const { t } = useI18n();
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-left text-xs">
        <thead className="text-ink-muted">
          <tr className="border-b border-line">
            <th className="py-2 pr-3 font-medium">{t('recent.colSource')}</th>
            <th className="py-2 pr-3 font-medium">{t('recoveryCard.date')}</th>
            <th className="py-2 pr-3 font-medium">HRV</th>
            <th className="py-2 pr-3 font-medium">{t('recoveryCard.restingHeartRate')}</th>
            <th className="py-2 pr-3 font-medium">{t('recoveryCard.sleep')}</th>
            <th className="py-2 pr-3 font-medium">{t('recoveryCard.sleepStages')}</th>
            <th className="py-2 pr-3 font-medium">{t('recoveryCard.sleepScore')}</th>
            <th className="py-2 pr-3 font-medium">{t('recoveryCard.trainingReadiness')}</th>
            <th className="py-2 pr-3 font-medium">{t('recoveryCard.recoveryTime')}</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={`${row.source_type}-${row.local_date}`} className="border-b border-line/60">
              <td className="py-2 pr-3">{sourceLabel(row.source_type)}</td>
              <td className="py-2 pr-3 font-mono">{row.local_date}</td>
              <td className="py-2 pr-3">
                {value(row.hrv_nightly_ms ?? row.hrv_rmssd_ms, ' ms')}
                {row.hrv_status ? ` · ${row.hrv_status}` : ''}
                {row.hrv_window_end ? <span className="block text-ink-muted">
                  {t('recoveryCard.hrvWindowEnd', { time: formatDateTimeInTimeZone(row.hrv_window_end, timeZone) })}
                </span> : null}
              </td>
              <td className="py-2 pr-3">{value(row.resting_hr, ' bpm')}</td>
              <td className="py-2 pr-3">{sleepDuration(row.sleep_total_s)}</td>
              <td className="py-2 pr-3">
                {([
                  ['deep', 'recoveryCard.deepSleep', row.sleep_deep_s],
                  ['light', 'recoveryCard.lightSleep', row.sleep_shallow_s],
                  ['rem', 'recoveryCard.remSleep', row.sleep_rem_s],
                  ['awake', 'recoveryCard.awakeTime', row.sleep_awake_s],
                ] as const).map(([key, label, seconds]) => {
                  const ratio = key === 'awake' ? undefined : row.sleep_stage_ratios_pct?.[key];
                  return <span className="block" key={key}>{t(label)} {seconds != null
                    ? (seconds < 60 ? `${seconds}s` : sleepDuration(seconds))
                    : value(ratio ?? null, '%')}</span>;
                })}
              </td>
              <td className="py-2 pr-3">{value(row.sleep_score)}</td>
              <td className="py-2 pr-3">{value(row.training_readiness)}</td>
              <td className="py-2 pr-3">{sleepDuration(row.recovery_time_s)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function unavailableText(data: RecoveryAnalysis): string[] {
  return data.missing_fields
    .filter((field) => fieldLabels()[field])
    .map((field) => fieldLabels()[field]);
}

export default function RecoveryCard({ query }: { query: AnalysisQuery }) {
  const { t } = useI18n();
  const { data, loading, error, reload } = useApi(
    () => getAnalysisRecovery(query),
    [query.range, query.start, query.end, query.as_of],
  );

  return (
    <Card
      title={t('recoveryCard.hrvSleepRecoveryData')}
      description={t('recoveryCard.readsOnlyDailyHealth')}
    >
      {loading ? (
        <div role="status" aria-label={t('recoveryCard.loadingHealthData')}>
          <Skeleton lines={5} />
        </div>
      ) : error ? (
        <AnalysisErrorMessage error={error} onRetry={reload} />
      ) : !data ? null : data.status === 'no_data' ? (
        <div className="rounded-panel border border-line bg-surface-sunken px-4 py-3 text-xs leading-relaxed text-ink-muted">
          <p className="font-medium text-ink">{t('recoveryCard.hrvSleepHealthData')}</p>

          <p className="mt-2">{t('recoveryCard.missingFields', { v1: unavailableText(data).join(t('listSeparator.enumeration')) })}</p>

        </div>
      ) : (
        <div className="space-y-3">
          <div className="flex flex-wrap items-center gap-2 text-[11px] text-ink-muted">
            <span className="rounded-full bg-surface-sunken px-2 py-0.5">{t('recoveryCard.vendorProvidedNotRecalculated')}</span>
            <span>{t('recoveryCard.sources', { source_count: data.source_count })}</span>
            <span>{t('recoveryCard.daysData', { days_with_data: data.days_with_data })}</span>
            {data.latest_date ? <span>{t('recoveryCard.latest', { latest_date: data.latest_date })}</span> : null}
            {data.partial_period ? <span>{t('performanceCard.periodIncomplete')}</span> : null}
          </div>
          <Table rows={data.observations.length ? [...data.observations.slice(-14)].reverse() : data.latest_by_source}
                 timeZone={data.timezone} />
          <p className="text-[11px] leading-relaxed text-ink-muted">
            {t('recoveryCard.vendorMetricNote')}
          </p>
        </div>
      )}
    </Card>
  );
}
