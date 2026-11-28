import type { ReactNode } from 'react';
import type { ApiError } from '../api/client';
import type { AnalysisSummary } from '../api/types';
import { formatHeartRate, formatPercent } from '../lib/format';
import { useI18n } from '../i18n';
import Card from './Card';
import ErrorPanel from './ErrorPanel';
import Skeleton from './Skeleton';

export interface HrCoverageCardProps {
  summary: AnalysisSummary | null;
  loading: boolean;
  error: ApiError | null;
  onRetry: () => void;
}

/** 心率质量卡：严格展示活动级摘要覆盖率，不重算、不把缺失显示成 0。 */
export default function HrCoverageCard({ summary, loading, error, onRetry }: HrCoverageCardProps) {
  const { t } = useI18n();
  const shell = (children: ReactNode) => (
    <Card title={t('hrCoverage.title')} description={t('hrCoverage.description')}>
      {children}
    </Card>
  );

  if (loading) return shell(<Skeleton lines={4} />);
  if (error) return shell(<ErrorPanel title={t('hrCoverage.loadFailed')} error={error} onRetry={onRetry} showRequestId={false} />);
  if (!summary) return shell(<p className="text-caption text-ink-muted">{t('hrCoverage.noSummary')}</p>);

  const coverage = summary.hr_coverage;
  const coverageText = coverage === null ? t('hrCoverage.denominatorMissing') : formatPercent(coverage);
  const hasCoverage = coverage !== null && coverage > 0;
  const description =
    coverage === null
      ? t('hrCoverage.descNull')
      : coverage === 0
        ? t('hrCoverage.descZero')
        : hasCoverage
          ? t('hrCoverage.descNormal')
          : t('hrCoverage.descNone');

  return shell(
    <>
      <div className="flex items-end gap-2">
        <span className={`rd-figure text-metric-lg ${hasCoverage ? 'text-ink' : 'text-ink-muted'}`}>
          {hasCoverage ? formatHeartRate(summary.avg_hr_exact ?? summary.avg_hr) : '—'}
        </span>
        <span className="mb-1 text-caption font-medium text-ink-muted">bpm</span>
        <span className="mb-1 ml-auto text-right">
          <span className="rd-eyebrow block">{t('hrCoverage.coverageLabel')}</span>
          <span className="tabular text-subtitle font-semibold text-ink">{coverageText}</span>
        </span>
      </div>
      <p className="mt-3 text-caption text-ink-secondary">{description}</p>
      {coverage !== null ? (
        <div
          className="mt-4 h-1 overflow-hidden rounded-full bg-surface-sunken"
          role="progressbar"
          aria-label={t('hrCoverage.progressAria', { value: formatPercent(coverage) })}
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={Math.round(coverage * 100)}
        >
          <div
            className="h-full rounded-full bg-series-3"
            style={{ width: `${Math.max(0, Math.min(100, coverage * 100))}%` }}
          />
        </div>
      ) : null}
      <details className="mt-4 border-t border-line pt-3 text-caption text-ink-secondary">
        <summary className="cursor-pointer">{t('sourcesPage.diagnostics')}</summary>
        <p className="mt-2">
          {t('hrCoverage.note')}
          <span className="text-ink-secondary">{t('hrCoverage.noteEmphasis')}</span>
          {t('hrCoverage.noteEnd')}
        </p>
        {summary.hr_valid_count > 0 ? (
          <p className="mt-1">
            {t('hrCoverage.validLine', { count: summary.hr_valid_count, seconds: summary.hr_valid_duration_s })}
          </p>
        ) : null}
      </details>
    </>,
  );
}
