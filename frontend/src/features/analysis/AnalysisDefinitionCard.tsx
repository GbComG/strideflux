import type { AnalysisSummary, AnalysisVolume } from '../../api/types';
import {
  ANALYSIS_METRICS,
  type AnalysisMetricKey,
} from '../../lib/analysis';
import {
  EMPTY_VALUE,
  formatPercent,
} from '../../lib/format';
import Card from '../../components/Card';
import { useI18n } from '../../i18n';

export interface AnalysisDefinitionCardProps {
  metric: AnalysisMetricKey;
  summary: AnalysisSummary | null;
  volume: AnalysisVolume | null;
  available: boolean;
}

/** 指标口径卡：字段、来源、样本量和不可用原因全部可追溯，不自行编写公式。 */
export default function AnalysisDefinitionCard({
  metric,
  summary,
  volume,
  available,
}: AnalysisDefinitionCardProps) {
  const { t } = useI18n();
  const definition = ANALYSIS_METRICS.find((item) => item.key === metric) ?? ANALYSIS_METRICS[0];
  const bucketCount = volume?.buckets.length ?? 0;
  const hasVolume = Boolean(volume);

  return (
    <Card
      title={t('analysisDefinitionCard.metricDefinition')}
      description={t('analysisDefinitionCard.explainsBackendFieldsStatistical')}
      padding="sm"
    >
      <h3 className="text-subtitle font-medium text-ink">{definition.label}</h3>
      <dl className="mt-3 space-y-2 text-[12px]">
        <div className="flex justify-between gap-3">
          <dt className="text-ink-muted">{t('analysisDefinitionCard.displayUnit')}</dt>
          <dd className="text-ink-secondary">{definition.unit}</dd>
        </div>
        <div className="flex justify-between gap-3">
          <dt className="text-ink-muted">{t('analysisDefinitionCard.backendField')}</dt>
          <dd className="break-all text-right font-mono text-ink-secondary">{definition.field}</dd>
        </div>
        <div className="flex justify-between gap-3">
          <dt className="text-ink-muted">{t('analysisDefinitionCard.dataSource')}</dt>
          <dd className="break-all text-right font-mono text-ink-secondary">{definition.source}</dd>
        </div>
        <div className="flex justify-between gap-3">
          <dt className="text-ink-muted">{t('analysisDefinitionCard.sampleSize')}</dt>
          <dd className="tabular text-ink-secondary">
            {summary ? t('analysisDefinitionCard.activitiesBuckets', { activity_count: summary.activity_count, bucketCount }) : EMPTY_VALUE}
          </dd>
        </div>
        {metric === 'hr' ? (
          <div className="flex justify-between gap-3">
            <dt className="text-ink-muted">{t('hrCoverage.coverageLabel')}</dt>
            <dd className="tabular text-ink-secondary">
              {summary ? formatPercent(summary.hr_coverage) : EMPTY_VALUE}
            </dd>
          </div>
        ) : null}
      </dl>
      <p className="mt-3 border-t border-line pt-3 text-[11px] leading-relaxed text-ink-muted">
        {definition.note}
      </p>
      {!available && hasVolume ? (
        <p className="mt-2 rounded-panel border border-warning/30 bg-warning-soft px-2.5 py-2 text-[11px] text-warning">
          {t('analysisDefinitionCard.whyCantBeComputed')}
        </p>
      ) : null}
    </Card>
  );
}
