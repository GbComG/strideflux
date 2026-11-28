import type { ApiError } from '../../api/client';
import type { AnalysisSummary } from '../../api/types';
import {
  ANALYSIS_METRICS,
  formatMetricValue,
  formatPeriodBounds,
  summaryMetricValue,
  type PreviousPeriodWindow,
} from '../../lib/analysis';
import Card from '../../components/Card';
import PeriodBadge from '../../components/PeriodBadge';
import Skeleton from '../../components/Skeleton';
import AnalysisErrorMessage from './AnalysisErrorMessage';
import { useI18n } from '../../i18n';

export interface PeriodComparisonProps {
  current: AnalysisSummary | null;
  previous: AnalysisSummary | null;
  previousWindow: PreviousPeriodWindow | null;
  loading: boolean;
  error: ApiError | null;
  onRetry: () => void;
}

/**
 * 周期对比：只并列两个真实 Summary 的绝对值。
 * 不计算变化率、不计算增长百分比、不评价训练表现。
 */
export default function PeriodComparison({
  current,
  previous,
  previousWindow,
  loading,
  error,
  onRetry,
}: PeriodComparisonProps) {
  const { t } = useI18n();
  return (
    <Card
      title={t('periodComparison.periodComparison')}
      description={t('periodComparison.absoluteValuesTwoBackend')}
      padding="sm"
    >
      {!current ? (
        <Skeleton lines={4} />
      ) : !previousWindow ? (
        <p className="text-caption text-ink-muted">{t('periodComparison.currentPeriodBoundariesCant')}</p>
      ) : loading ? (
        <Skeleton lines={4} />
      ) : error ? (
        <AnalysisErrorMessage error={error} onRetry={onRetry} title={t('periodComparison.failedLoadPreviousPeriod')} />
      ) : !previous ? (
        <p className="text-caption text-ink-muted">{t('periodComparison.noBackendSummaryAvailable')}</p>
      ) : (
        <div className="space-y-3">
          <div className="grid grid-cols-2 gap-3 text-[11px]">
            <div className="rounded-panel border border-line bg-surface-sunken p-2.5">
              <p className="mb-1 flex items-center gap-1.5 text-ink-muted">
                {t('periodComparison.currentPeriod')}
                <PeriodBadge partial={current.partial_period} />
              </p>
              <p className="font-mono text-ink-secondary">{formatPeriodBounds(current)}</p>
            </div>
            <div className="rounded-panel border border-line bg-surface-sunken p-2.5">
              <p className="mb-1 text-ink-muted">{previousWindow.label}</p>
              <p className="font-mono text-ink-secondary">{formatPeriodBounds(previous)}</p>
            </div>
          </div>

          <div className="overflow-hidden rounded-panel border border-line">
            <table className="w-full border-collapse text-left text-[12px]">
              <thead className="bg-surface-raised text-ink-muted">
                <tr>
                  <th className="px-2.5 py-2 font-medium">{t('periodComparison.metric')}</th>
                  <th className="px-2.5 py-2 text-right font-medium">{t('periodComparison.current')}</th>
                  <th className="px-2.5 py-2 text-right font-medium">{t('periodComparison.previousPeriod')}</th>
                </tr>
              </thead>
              <tbody>
                {ANALYSIS_METRICS.map((definition) => (
                  <tr key={definition.key} className="border-t border-line/60">
                    <td className="px-2.5 py-2 text-ink-secondary">{definition.label}</td>
                    <td className="tabular px-2.5 py-2 text-right text-ink">
                      {formatMetricValue(definition.key, summaryMetricValue(current, definition.key))}
                    </td>
                    <td className="tabular px-2.5 py-2 text-right text-ink-secondary">
                      {formatMetricValue(definition.key, summaryMetricValue(previous, definition.key))}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="text-[11px] leading-relaxed text-ink-muted">
            {t('periodComparison.comparisonUsesBackendValues', { v1: current.partial_period ? t('periodComparison.stillProgress') : t('periodComparison.complete'), v2: previous.partial_period ? t('periodComparison.previousPeriodAlsoStill') : t('periodComparison.previousPeriodComplete') })}
          </p>
        </div>
      )}
    </Card>
  );
}
