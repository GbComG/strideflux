import type { ApiError } from '../../api/client';
import type { AnalysisHrZones } from '../../api/types';
import { formatDuration, formatPercent } from '../../lib/format';
import Card from '../../components/Card';
import EmptyState from '../../components/EmptyState';
import Skeleton from '../../components/Skeleton';
import AnalysisErrorMessage from './AnalysisErrorMessage';
import { useI18n, type MessageKey } from '../../i18n';

export interface AnalysisHrZonesCardProps {
  data: AnalysisHrZones | null;
  loading: boolean;
  error: ApiError | null;
  onRetry: () => void;
}

/** 区间名称随当前语言在渲染期解析；Z1–Z5 编号本身是后端口径，不翻译。 */
const ZONE_LABEL_KEYS: Record<string, MessageKey> = {
  Z1: 'hrZoneNames.z1',
  Z2: 'hrZoneNames.z2',
  Z3: 'hrZoneNames.z3',
  Z4: 'hrZoneNames.z4',
  Z5: 'hrZoneNames.z5',
};

const ZONE_COLOR: Record<string, string> = {
  Z1: 'bg-sky-400/70',
  Z2: 'bg-emerald-400/70',
  Z3: 'bg-amber-400/70',
  Z4: 'bg-orange-500/70',
  Z5: 'bg-rose-500/70',
};

/**
 * 心率区间分布（活动级摘要口径）。
 * 数字全部来自 GET /analysis/hr-zones；基线缺失时后端返回 409，此处给配置指引。
 */
export default function AnalysisHrZonesCard({
  data,
  loading,
  error,
  onRetry,
}: AnalysisHrZonesCardProps) {
  const { t } = useI18n();
  const missingBaseline = error?.http_status === 409;

  return (
    <Card
      title={t('analysisHrZonesCard.heartRateZoneDistribution')}
      description={t('analysisHrZonesCard.activitiesAssignedZonesAverage')}
      padding="sm"
    >
      {loading ? (
        <Skeleton lines={5} />
      ) : error ? (
        missingBaseline ? (
          <div className="rounded-panel border border-warning/30 bg-warning-soft px-3 py-3 text-[12px] leading-relaxed text-warning">
            {error.message}
            <span className="mt-1 block text-ink-muted">
              {t('analysisHrZonesCard.firstFillBaselinesSuch')}
            </span>
          </div>
        ) : (
          <AnalysisErrorMessage error={error} onRetry={onRetry} title={t('analysisHrZonesCard.failedLoadHeartRate')} />
        )
      ) : data ? (
        data.sample_size === 0 ? (
          <EmptyState
            title={t('analysisHrZonesCard.noUsableHeartRate')}
            description={t('analysisHrZonesCard.activitiesWithoutAverageHeart')}
            hint="/analysis/hr-zones"
            compact
          />
        ) : (
          <div className="space-y-2.5">
            {data.zones.map((zone) => (
              <div key={zone.zone}>
                <div className="mb-1 flex items-baseline justify-between gap-2 text-[11px]">
                  <span className="text-ink">
                    <span className="font-mono">{zone.zone}</span>
                    <span className="ml-1 text-ink-muted">
                      {ZONE_LABEL_KEYS[zone.zone] ? t(ZONE_LABEL_KEYS[zone.zone]) : ''} · {zone.lower_bpm}–{zone.upper_bpm}
                    </span>
                  </span>
                  <span className="tabular text-ink-muted">
                    {formatDuration(zone.seconds)} · {formatPercent(zone.percent / 100)}
                  </span>
                </div>
                <div className="h-1.5 overflow-hidden rounded-full bg-surface-sunken">
                  <div
                    className={`h-full rounded-full ${ZONE_COLOR[zone.zone] ?? 'bg-accent'}`}
                    style={{ width: `${Math.min(100, Math.max(zone.percent, zone.seconds > 0 ? 2 : 0))}%` }}
                  />
                </div>
              </div>
            ))}
          </div>
        )
      ) : (
        <Skeleton lines={5} />
      )}
      {data ? (
        <p className="mt-3 border-t border-line pt-3 text-[11px] text-ink-muted">
          {t('analysisHrZonesCard.validHeartRateModel', { sample_size: data.sample_size, activity_count: data.activity_count, v3: data.unclassified_seconds > 0
            ? t('analysisHrZonesCard.unclassified', { v1: formatDuration(data.unclassified_seconds) })
            : '', v4: ' · ' })} <span className="font-mono">{data.model}</span>
        </p>
      ) : null}
    </Card>
  );
}
