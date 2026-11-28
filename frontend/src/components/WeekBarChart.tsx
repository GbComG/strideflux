import type { WeekSlot } from '../lib/week';
import { formatDistanceMeters } from '../lib/format';
import { useI18n } from '../i18n';

export interface WeekBarChartProps {
  slots: WeekSlot[];
  /** 当前日期槽位使用强调色；其他有值柱使用中性序列色 */
  height?: number;
}

/**
 * 七日柱图：只接收已映射好的 7 个日历槽位。
 * - 未来：无柱，标“未来”，基线虚线
 * - 已发生无活动：无柱，标“无”
 * - 有活动：数值来自 volume.buckets，不补零、不聚合
 * 视觉：中性柱 + 当日品牌色柱；底部为跑道式刻度线。
 */
export default function WeekBarChart({ slots, height = 196 }: WeekBarChartProps) {
  const { t } = useI18n();
  if (slots.length !== 7) {
    return (
      <div className="rounded-panel border border-dashed border-line bg-surface-sunken p-4 text-caption text-ink-muted">
        {t('weekChart.unavailable')}
      </div>
    );
  }

  const maxDistance = Math.max(...slots.map((slot) => slot.bucket?.total_distance_m ?? 0), 0);
  const slotValue = (slot: WeekSlot) =>
    slot.kind === 'future'
      ? t('weekChart.future')
      : slot.kind === 'no_activity'
        ? t('weekChart.noActivity')
        : `${formatDistanceMeters(slot.bucket?.total_distance_m)} km`;
  const ariaLabel = slots
    .map((slot) => t('weekChart.slotAria', { date: slot.dateKey, weekday: slot.weekday, value: slotValue(slot) }))
    .join(t('weekChart.separator'));

  return (
    <div className="w-full" role="img" aria-label={t('weekChart.aria', { detail: ariaLabel })} data-testid="week-bar-chart">
      <div className="flex items-stretch gap-1.5 sm:gap-2.5" style={{ height }}>
        {slots.map((slot) => {
          const distance = slot.bucket?.total_distance_m ?? 0;
          const barPercent = maxDistance > 0 && distance > 0 ? Math.max(8, (distance / maxDistance) * 100) : 0;
          const isCurrent = slot.isToday;
          return (
            <div
              key={slot.dateKey}
              className="flex h-full min-w-0 flex-1 flex-col items-center gap-2"
              data-testid={`week-slot-${slot.dateKey}`}
              data-kind={slot.kind}
            >
              <span
                className={`tabular whitespace-nowrap text-[11px] ${
                  slot.kind === 'recorded' ? (isCurrent ? 'font-semibold text-accent' : 'text-ink-secondary') : 'text-ink-muted'
                }`}
              >
                {slot.kind === 'future'
                  ? t('weekChart.future')
                  : slot.kind === 'no_activity'
                    ? t('weekChart.none')
                    : `${formatDistanceMeters(distance)} km`}
              </span>
              <div className="relative flex min-h-0 w-full flex-1 items-end justify-center">
                {slot.kind !== 'future' && distance > 0 ? (
                  <div
                    className={`w-[min(40px,62%)] rounded-t-[3px] transition-[height] duration-300 ${
                      isCurrent ? 'bg-series-1' : 'bg-series-neutral'
                    }`}
                    style={{ height: `${barPercent}%` }}
                    title={`${slot.dateKey} · ${formatDistanceMeters(distance)} km`}
                  />
                ) : null}
                {slot.kind === 'future' ? (
                  <div className="absolute bottom-0 h-px w-full border-t border-dashed border-line-strong" />
                ) : null}
              </div>
              <div className={`flex w-full flex-col items-center border-t-2 pt-2 ${isCurrent ? 'border-accent' : 'border-line'}`}>
                <span className={`whitespace-nowrap text-caption ${isCurrent ? 'font-semibold text-ink' : 'text-ink-secondary'}`}>
                  {slot.weekday}
                </span>
                <span className={`tabular text-[11px] ${isCurrent ? 'text-accent' : 'text-ink-muted'}`}>{slot.dayNumber}</span>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
