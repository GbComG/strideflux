import { useMemo } from 'react';
import type { EChartsOption } from 'echarts';
import EChart from '../charts/EChart';
import Card from '../components/Card';
import EmptyState from '../components/EmptyState';
import Skeleton from '../components/Skeleton';
import StatCard from '../components/StatCard';
import StatusBadge from '../components/StatusBadge';
import { useApi } from '../hooks/useApi';
import { getTrainingLoad, getTrainingStatus } from '../api/trainingMetrics';
import type { TrainingLoadDay } from '../api/trainingMetrics';
import { EMPTY_VALUE, formatDateTimeInTimeZone } from '../lib/format';
import ErrorPanel from '../components/ErrorPanel';
import { useI18n } from '../i18n';
import { useChartPalette } from '../theme/useChartPalette';

interface Props {
  timeZone: string;
  timeZoneReady: boolean;
  /** 用户 Summary 的本地日期（YYYY-MM-DD）；缺省时退回浏览器本地日期。 */
  endDate?: string;
}

function isoLocalDate(value: Date): string {
  const year = value.getFullYear();
  const month = String(value.getMonth() + 1).padStart(2, '0');
  const day = String(value.getDate()).padStart(2, '0');
  return `${year}-${month}-${day}`;
}

function isoUtcDate(value: Date): string {
  const year = value.getUTCFullYear();
  const month = String(value.getUTCMonth() + 1).padStart(2, '0');
  const day = String(value.getUTCDate()).padStart(2, '0');
  return `${year}-${month}-${day}`;
}

/** 以用户本地日期为终点计算最近 28 天；只用于请求参数，不做服务端日期推算。 */
function last28Days(endDate?: string): { start: string; end: string } {
  const end = endDate ? new Date(`${endDate}T00:00:00Z`) : new Date();
  if (endDate) {
    const start = new Date(end.getTime());
    start.setUTCDate(start.getUTCDate() - 27);
    return { start: isoUtcDate(start), end: endDate };
  }
  const start = new Date(end.getFullYear(), end.getMonth(), end.getDate() - 27);
  return { start: isoLocalDate(start), end: isoLocalDate(end) };
}

function latestDay(days: TrainingLoadDay[]): TrainingLoadDay | null {
  return days.length ? days[days.length - 1] : null;
}

function numberOrDash(value: number | null): number | null {
  return value;
}

export default function TrainingMetricsPanel({ timeZone, timeZoneReady, endDate }: Props) {
  const { t, locale } = useI18n();
  const palette = useChartPalette();
  const range = useMemo(() => last28Days(endDate), [endDate]);
  const loadState = useApi(() => getTrainingLoad({
    start_date: range.start,
    end_date: range.end,
  }), [range.start, range.end]);
  const statusState = useApi(() => getTrainingStatus(range.end), [range.end]);

  const load = loadState.data;
  const latest = latestDay(load?.days ?? []);
  const status = statusState.data;

  const chartOption = useMemo<EChartsOption>(() => {
    const days = load?.days ?? [];
    return {
      grid: { left: 40, right: 16, top: 36, bottom: 28 },
      tooltip: { trigger: 'axis' },
      legend: { top: 0, right: 0 },
      xAxis: {
        type: 'category',
        data: days.map((day) => day.date.slice(5)),
      },
      yAxis: {
        type: 'value',
        name: t('trainingMetrics.chartYAxis'),
        nameTextStyle: { align: 'left' },
      },
      series: [
        {
          // ATL（急性负荷）：负荷序列色
          name: t('trainingMetrics.seriesAtl'),
          type: 'line',
          smooth: true,
          showSymbol: false,
          connectNulls: false,
          data: days.map((day) => day.acute_load),
          lineStyle: { width: 2, color: palette.load },
          itemStyle: { color: palette.load },
        },
        {
          // CTL（慢性负荷）：中性对照序列
          name: t('trainingMetrics.seriesCtl'),
          type: 'line',
          smooth: true,
          showSymbol: false,
          connectNulls: false,
          data: days.map((day) => day.chronic_load),
          lineStyle: { width: 2, color: palette.inkSecondary },
          itemStyle: { color: palette.inkSecondary },
        },
      ],
    };
    // locale 变化时重建图例文本
  }, [load, palette, t, locale]);

  return (
    <Card
      eyebrow={t('dashboard.sectionLoad')}
      title={t('trainingMetrics.title')}
      description={t('trainingMetrics.description')}
      padding="md"
    >
      {loadState.loading ? (
        <Skeleton lines={6} />
      ) : loadState.error ? (
        <ErrorPanel title={t('trainingMetrics.loadFailed')} error={loadState.error} onRetry={loadState.reload} showRequestId={false} />
      ) : load?.status === 'empty' ? (
        <EmptyState
          title={t('trainingMetrics.emptyTitle')}
          description={t('trainingMetrics.emptyDescription', { start: range.start, end: range.end })}
          compact
        />
      ) : (
        <div className="space-y-5">
          {load?.status === 'insufficient_data' ? (
            <p className="rounded-panel border border-warning/30 bg-warning-soft px-3 py-2 text-caption text-ink-secondary">
              {t('trainingMetrics.insufficient')}
            </p>
          ) : null}

          <div className="grid grid-cols-2 gap-x-6 gap-y-4 border-b border-line pb-5 sm:grid-cols-3 xl:grid-cols-5 xl:divide-x xl:divide-line [&>*]:xl:pl-6 [&>*:first-child]:xl:pl-0">
            <StatCard variant="inline" label="ATL" value={numberOrDash(latest?.acute_load ?? null)} hint={t('trainingMetrics.atlHint')} />
            <StatCard variant="inline" label="CTL" value={numberOrDash(latest?.chronic_load ?? null)} hint={t('trainingMetrics.ctlHint')} />
            <StatCard variant="inline" label="ACWR" value={numberOrDash(latest?.load_ratio ?? null)} hint={t('trainingMetrics.acwrHint')} />
            <StatCard
              variant="inline"
              label={t('trainingMetrics.acwrPercent')}
              value={numberOrDash(latest?.acwr_percent ?? null)}
              unit="pct"
              hint={t('trainingMetrics.acwrPercentHint')}
            />
            <StatCard
              variant="inline"
              label={t('trainingMetrics.acwrStatus')}
              value={latest?.acwr_status ?? null}
              hint={t('trainingMetrics.acwrStatusHint')}
            />
          </div>

          <div className="flex flex-wrap items-center gap-x-5 gap-y-1 text-[11px] text-ink-muted">
            <span>{t('trainingMetrics.dataDate', { value: latest?.date ?? EMPTY_VALUE })}</span>
            <span>{t('trainingMetrics.source', { value: load?.source_type ?? EMPTY_VALUE })}</span>
            <span>
              {t('trainingMetrics.updatedAt', {
                value: timeZoneReady ? formatDateTimeInTimeZone(latest?.fetched_at ?? null, timeZone) : EMPTY_VALUE,
              })}
            </span>
            <span>
              {t('trainingMetrics.optimal', {
                value:
                  latest?.optimal_chronic_load_min != null && latest?.optimal_chronic_load_max != null
                    ? t('trainingMetrics.optimalRange', {
                        min: latest.optimal_chronic_load_min,
                        max: latest.optimal_chronic_load_max,
                      })
                    : EMPTY_VALUE,
              })}
            </span>
          </div>

          {latest?.missing_fields.length ? (
            <details className="text-caption text-ink-secondary">
              <summary className="cursor-pointer">{t('sourcesPage.diagnostics')}</summary>
              <p className="mt-2">{t('trainingMetrics.missingFields', { fields: latest.missing_fields.join(', ') })}</p>
            </details>
          ) : null}

          <EChart
            option={chartOption}
            height={280}
            empty={(load?.days.length ?? 0) === 0}
            emptyTitle={t('trainingMetrics.chartEmptyTitle')}
            emptyHint={t('trainingMetrics.chartEmptyHint')}
            ariaLabel={t('trainingMetrics.chartAria')}
          />
        </div>
      )}

      <div className="mt-5 border-t border-line pt-4">
        <h3 className="rd-eyebrow">{t('trainingMetrics.statusTitle')}</h3>
        {statusState.loading ? (
          <Skeleton lines={2} />
        ) : statusState.error ? (
          <p className="mt-2 text-caption text-danger" role="alert">
            {statusState.error.code} · {statusState.error.message}
          </p>
        ) : status?.status === 'empty' ? (
          <p className="mt-2 text-caption text-ink-muted">{t('trainingMetrics.statusEmpty', { date: status.date })}</p>
        ) : (
          <div className="mt-2.5 flex flex-wrap items-center gap-x-4 gap-y-2 text-caption text-ink-secondary">
            <StatusBadge variant="info">{status?.value?.raw_status_name ?? t('trainingMetrics.statusNameMissing')}</StatusBadge>
            <span>{t('trainingMetrics.rawCode', { value: status?.value?.raw_status_code ?? EMPTY_VALUE })}</span>
            <span>{t('trainingMetrics.date', { value: status?.value?.date ?? status?.date ?? EMPTY_VALUE })}</span>
            <span>{t('trainingMetrics.source', { value: status?.source_type ?? EMPTY_VALUE })}</span>
            <span>
              {t('trainingMetrics.updatedAt', {
                value: timeZoneReady ? formatDateTimeInTimeZone(status?.value?.fetched_at ?? null, timeZone) : EMPTY_VALUE,
              })}
            </span>
            {status?.status === 'insufficient_data' ? (
              <span className="text-ink-muted">
                {t('trainingMetrics.missing', {
                  value:
                    status.value?.missing_fields.join(', ') || status.missing_reason || t('trainingMetrics.partialMissing'),
                })}
              </span>
            ) : null}
          </div>
        )}
        <p className="mt-2.5 text-[11px] text-ink-muted">{t('trainingMetrics.statusNote')}</p>
      </div>
    </Card>
  );
}
