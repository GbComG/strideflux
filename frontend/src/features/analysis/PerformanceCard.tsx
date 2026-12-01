import { Link } from 'react-router-dom';
import { getAnalysisPerformance } from '../../api/analysis';
import type {
  AnalysisPerformance,
  AnalysisQuery,
  PerformanceAbility,
  PerformanceDistanceKey,
  PerformancePrediction,
  PerformanceTarget,
} from '../../api/types';
import Card from '../../components/Card';
import Skeleton from '../../components/Skeleton';
import { useApi } from '../../hooks/useApi';
import {
  formatDateTimeInTimeZone,
  formatDecimal,
  formatPace,
} from '../../lib/format';
import AnalysisErrorMessage from './AnalysisErrorMessage';
import { useI18n, translate } from '../../i18n';

function warningText(code: string): string {
  return ({
    PREDICTIONS_NOT_RACE_RESULTS: translate('performanceCard.predictionNotRaceResult'),
    ANCHORS_ARE_RECORDED_ACTIVITIES_NOT_TAGGED_RACES: translate('performanceCard.anchorsRecordedMeasuredActivities'),
    ESTIMATED_PB_EXCLUDED: translate('performanceCard.pbsEstimatedAveragePace'),
    NO_RECENT_ACTUAL_PB: translate('performanceCard.noMeasuredAnchorRecent'),
    MARATHON_PREDICTION_OPTIMISTIC_RISK: translate('performanceCard.withoutMeasuredMarathonAnchor'),
  } as Record<string, string>)[code] ?? code;
}

function reasonText(code: string): string {
  return ({
    NO_ACTUAL_PB: translate('performanceCard.noMeasuredAnchorAt'),
    SINGLE_ANCHOR: translate('performanceCard.singleAnchorNoCross'),
    NO_ACTUAL_TARGET: translate('performanceCard.noMeasuredResultAt'),
    LONG_EXTRAPOLATION: translate('performanceCard.longExtrapolationSpan'),
    ANCHOR_OLDER_THAN_1Y: translate('performanceCard.anchorOlderThan1'),
    WIDE_ANCHOR_SPREAD: translate('performanceCard.predictionsDifferentAnchorsDisagree'),
    MARATHON_ENDURANCE_UNKNOWN: translate('performanceCard.noMeasuredMarathonEndurance'),
    NO_RECENT_ACTUAL_PB: translate('performanceCard.noMeasuredAnchorRecent2'),
    NO_PRIOR_ACTUAL_PB: translate('performanceCard.noMeasuredAnchorBefore'),
  } as Record<string, string>)[code] ?? code;
}

function confidenceText(level: string): string {
  return ({ high: translate('performanceCard.high'), medium: translate('performanceCard.medium'), low: translate('performanceCard.low') } as Record<string, string>)[level] ?? '';
}

export function formatPerformanceTime(seconds: number | null): string {
  if (seconds === null || !Number.isFinite(seconds)) return '—';
  const safe = Math.max(0, Math.round(seconds));
  const hours = Math.floor(safe / 3600);
  const minutes = Math.floor((safe % 3600) / 60);
  const rest = safe % 60;
  if (hours > 0) return `${hours}:${String(minutes).padStart(2, '0')}:${String(rest).padStart(2, '0')}`;
  return `${minutes}:${String(rest).padStart(2, '0')}`;
}

function distanceLabel(key: PerformanceDistanceKey): string {
  return { '5k': '5K', '10k': '10K', half: translate('performanceCard.halfMarathon'), full: translate('performanceCard.marathon') }[key];
}

function basisText(basis: 'activity_total' | 'lap_segment'): string {
  return basis === 'activity_total' ? translate('performanceCard.wholeActivityDistance') : translate('performanceCard.continuousSegment');
}

function AbilityLine({ ability, label }: { ability: PerformanceAbility; label: string }) {
  const { t } = useI18n();
  if (!ability.available || ability.equivalent_5k_s === null || !ability.source) {
    return (
      <div>
        <p className="text-[11px] text-ink-muted">{label}</p>
        <p className="font-mono text-body text-ink-muted">{t('metricSelector.unavailable')}</p>
        <p className="text-[11px] text-ink-muted">{ability.reason ?? t('performanceCard.noMeasuredAnchor')}</p>
      </div>
    );
  }
  return (
    <div>
      <p className="text-[11px] text-ink-muted">{label}</p>
      <p className="font-mono text-body font-semibold text-ink">{formatPerformanceTime(ability.equivalent_5k_s)}</p>
      <p className="text-[11px] text-ink-muted">
        {t('performanceCard.fiveKEquivalent', { v1: ability.source.derived ? t('performanceCard.converted', { v1: distanceLabel(ability.source.distance_key) }) : t('performanceCard.measured', { v1: distanceLabel(ability.source.distance_key) }) })}
      </p>
    </div>
  );
}

function PredictionCell({ prediction, timezone }: { prediction: PerformancePrediction; timezone: string }) {
  const { t } = useI18n();
  return (
    <div>
      <p className="font-mono text-body font-semibold text-ink">{formatPerformanceTime(prediction.time_s)}</p>
      <p className="text-[11px] text-ink-muted">
        {t('performanceCard.range', { v1: formatPerformanceTime(prediction.lower_s), v2: formatPerformanceTime(prediction.upper_s), v3: ' ', v4: formatDecimal(prediction.lower_margin_pct, 1), v5: formatDecimal(prediction.upper_margin_pct, 1) })}
      </p>
      <p className="mt-1 text-[11px] text-ink-secondary">
        {t('performanceCard.confidenceAnchorsSpread', { v1: confidenceText(prediction.confidence), anchor_count: prediction.anchor_count, v3: formatDecimal(prediction.spread_pct, 1) })}
      </p>
      {prediction.reason_codes.length > 0 && (
        <p className="mt-1 text-[11px] text-ink-muted">
          {prediction.reason_codes.map((code) => reasonText(code)).join(t('listSeparator.semicolon'))}
        </p>
      )}
      <p className="sr-only">{t('performanceCard.timeZone', { timezone })}</p>
    </div>
  );
}

function TargetRow({ target, timezone }: { target: PerformanceTarget; timezone: string }) {
  const { t } = useI18n();
  return (
    <tr className="border-t border-line align-top">
      <th scope="row" className="py-2 pr-3 text-left font-medium">
        {target.label}
        <span className="ml-1 block text-[11px] font-normal text-ink-muted">
          {formatDecimal(target.distance_m / 1000, 2)} km
        </span>
      </th>
      <td className="py-2 pr-3">
        {target.actual ? (
          <>
            <p className="font-mono text-body font-semibold text-ink">{formatPerformanceTime(target.actual.time_s)}</p>
            <p className="text-[11px] text-ink-muted">
              {t('performanceCard.kmMeasured', { v1: formatPace(target.actual.pace_s_per_km), v2: basisText(target.actual.basis) })}
            </p>
            <Link
              to={'/activities/' + target.actual.activity_id}
              className="mt-1 block text-[11px] text-accent underline-offset-2 hover:underline"
            >
              {formatDateTimeInTimeZone(target.actual.started_at, timezone)}
            </Link>
          </>
        ) : (
          <p className="text-caption text-ink-muted">{t('performanceCard.noMeasuredResultsYet')}</p>
        )}
      </td>
      <td className="py-2 pr-3">
        {target.prediction ? (
          <PredictionCell prediction={target.prediction} timezone={timezone} />
        ) : (
          <span className="text-[11px] text-ink-muted">{t('performanceCard.notComputableNoMeasured')}</span>
        )}
      </td>
      <td className="py-2 text-[11px] text-ink-secondary">
        {target.status === 'actual' ? t('performanceCard.measured2') : target.status === 'predicted' ? t('performanceCard.predictedOnly') : t('metricSelector.unavailable')}
        {target.actual && target.prediction && target.model_minus_actual_pct !== null && (
          <span className="mt-1 block text-ink-muted">
            {t('performanceCard.modelBacktest', { v1: target.model_minus_actual_pct > 0 ? '+' : '', v2: formatDecimal(target.model_minus_actual_pct, 1) })}
          </span>
        )}
      </td>
    </tr>
  );
}

export default function PerformanceCard({ query }: { query: AnalysisQuery }) {
  const { t } = useI18n();
  const { data, loading, error, reload } = useApi(
    () => getAnalysisPerformance(query),
    [query.range, query.start, query.end, query.as_of],
  );

  return (
    <Card
      title={t('performanceCard.runningAbilityRaceTime')}
      description={t('performanceCard.usesRecordedMeasuredResults')}
    >
      {loading ? (
        <div role="status" aria-label={t('performanceCard.calculatingRunningAbility')}>
          <Skeleton lines={6} />
        </div>
      ) : error ? (
        <AnalysisErrorMessage error={error} title={t('performanceCard.failedLoadAbilityAssessment')} onRetry={reload} />
      ) : !data ? null : (
        <PerformanceBody data={data} />
      )}
    </Card>
  );
}

function PerformanceBody({ data }: { data: AnalysisPerformance }) {
  const { t } = useI18n();
  const model =
    data.model.source === 'personal_fit' && data.model.fit
      ? t('performanceCard.personalFitKR', { v1: formatDecimal(data.model.exponent, 3), v2: formatDecimal(data.model.fit.r2, 2), points: data.model.fit.points })
      : `Riegel k=${formatDecimal(data.model.exponent, 2)}`;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2 text-[11px] text-ink-muted">
        <span className="rounded-full bg-surface-sunken px-2 py-0.5">{t('performanceCard.measuredAnchors', { actual_anchor_count: data.summary.actual_anchor_count })}</span>
        <span className="rounded-full bg-surface-sunken px-2 py-0.5">{model}</span>
        <span>{t('performanceCard.recent', { range: data.range })}</span>
        <span>{t('performanceCard.estimatedPbsExcluded', { estimated_pb_excluded_count: data.summary.estimated_pb_excluded_count })}</span>
        {data.partial_period ? <span>{t('performanceCard.periodIncomplete')}</span> : null}
      </div>

      {data.status === 'no_anchor' ? (
        <div className="rounded-panel border border-line bg-surface-sunken px-4 py-3 text-xs leading-relaxed text-ink-muted">
          <p className="font-medium text-ink">{t('performanceCard.noMeasuredResultsAvailable')}</p>
          <p className="mt-1">
            {t('performanceCard.noMeasuredPb5k')}
          </p>
          <p className="mt-2">{t('performanceCard.reason', { v1: data.reason_codes.map((code) => reasonText(code)).join(t('listSeparator.semicolon')) })}</p>
        </div>
      ) : (
        <>
          <div className="grid grid-cols-1 gap-3 rounded-panel border border-line bg-surface-sunken px-4 py-3 sm:grid-cols-3">
            <AbilityLine ability={data.current_ability} label={t('performanceCard.currentAbility')} />
            <AbilityLine ability={data.prior_ability} label={t('performanceCard.abilityBeforeRecentWindow')} />
            <div>
              <p className="text-[11px] text-ink-muted">{t('performanceCard.recentChange')}</p>
              {data.change.available && data.change.recent_vs_prior_pct !== null ? (
                <>
                  <p className="font-mono text-body font-semibold text-ink">
                    {data.change.recent_vs_prior_pct > 0 ? '+' : ''}
                    {formatDecimal(data.change.recent_vs_prior_pct, 1)}%
                  </p>
                  <p className="text-[11px] text-ink-muted">
                    {t('performanceCard.fiveKEquivalent', { v1: data.change.direction === 'faster' ? t('performanceCard.fasterRecently') : data.change.direction === 'slower' ? t('performanceCard.slowerRecently') : t('performanceCard.aboutSame') })}
                  </p>
                </>
              ) : (
                <>
                  <p className="font-mono text-body text-ink-muted">{t('metricSelector.unavailable')}</p>
                  <p className="text-[11px] text-ink-muted">{reasonText(data.change.reason ?? '')}</p>
                </>
              )}
            </div>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full text-left text-caption">
              <caption className="sr-only">{t('performanceCard.measuredResultsModelPredictions')}</caption>
              <thead>
                <tr className="text-[11px] text-ink-muted">
                  <th scope="col" className="pb-1 pr-3 font-medium">{t('activityDetail.distance')}</th>
                  <th scope="col" className="pb-1 pr-3 font-medium">{t('performanceCard.recordedMeasured')}</th>
                  <th scope="col" className="pb-1 pr-3 font-medium">{t('performanceCard.modelPrediction')}</th>
                  <th scope="col" className="pb-1 font-medium">{t('performanceCard.status')}</th>
                </tr>
              </thead>
              <tbody>
                {data.targets.map((target) => (
                  <TargetRow key={target.distance_key} target={target} timezone={data.timezone} />
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}

      <div className="rounded-panel border border-line px-4 py-3 text-[11px] leading-relaxed text-ink-secondary">
        <p className="font-medium text-ink">{t('performanceCard.basisCalculationVerifiable')}</p>
        <p className="mt-1 font-mono">T2 = T1 × (D2/D1)^k</p>
        <p>
          {t('performanceCard.exponentKMarathonMinimum', { v1: data.model.source === 'personal_fit' ? t('performanceCard.personalFit', { v1: formatDecimal(data.model.exponent, 3) }) : `Riegel ${formatDecimal(data.model.exponent, 2)}`, v2: formatDecimal(data.model.marathon_min_exponent, 2) })}
        </p>
        <p>
          {t('performanceCard.predictionRangeHeuristicError', { note: data.training_context.note })}
        </p>
        <p className="mt-1">
          {t('performanceCard.sampleAllTimeRecent', { all_time_sample_size: data.summary.all_time_sample_size, recent_sample_size: data.summary.recent_sample_size, activity_count: data.training_context.activity_count, v4: formatDecimal(data.training_context.total_distance_km, 2), v5: ' ', algorithm_version: data.algorithm_version, metric_definition_ref: data.metric_definition_ref })}
        </p>
      </div>

      {data.warnings.length > 0 && (
        <div className="text-[11px] leading-relaxed text-ink-muted">
          {data.warnings.map((warning) => (
            <p key={warning}>· {warningText(warning)}</p>
          ))}
        </div>
      )}
    </div>
  );
}
