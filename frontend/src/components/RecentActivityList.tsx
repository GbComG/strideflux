import { Link } from 'react-router-dom';
import type { ApiError } from '../api/client';
import type { Activity } from '../api/types';
import { EMPTY_VALUE, formatDateTimeInTimeZone, formatDistanceMeters, formatHeartRate, formatPace, formatSource } from '../lib/format';
import { useI18n } from '../i18n';
import Card from './Card';
import EmptyState from './EmptyState';
import ErrorPanel from './ErrorPanel';
import Skeleton from './Skeleton';

export interface RecentActivityListProps {
  activities: Activity[];
  loading: boolean;
  error: ApiError | null;
  timeZone: string;
  /** 用户时区尚在加载时，时间列显示 —，避免先显示 UTC 再闪变。 */
  timeZoneReady?: boolean;
  onRetry: () => void;
}

/** 最近活动：只渲染接口实际返回的数据；缺值显示 —，不生成示例行。 */
export default function RecentActivityList({
  activities,
  loading,
  error,
  timeZone,
  timeZoneReady = true,
  onRetry,
}: RecentActivityListProps) {
  const { t } = useI18n();
  return (
    <Card
      title={t('recent.title')}
      description={t('recent.description')}
      padding="none"
      actions={
        <Link to="/activities" className="rd-btn rd-btn-ghost">
          {t('common.viewAll')} →
        </Link>
      }
    >
      {loading ? (
        <div className="p-5">
          <Skeleton lines={5} />
        </div>
      ) : error ? (
        <div className="p-5">
          <ErrorPanel title={t('recent.loadFailed')} error={error} onRetry={onRetry} showRequestId={false} />
        </div>
      ) : activities.length === 0 ? (
        <div className="p-5">
          <EmptyState title={t('recent.emptyTitle')} description={t('recent.emptyDescription')} compact />
        </div>
      ) : (
        <div className="overflow-x-auto pb-1">
          <table className="rd-table min-w-[760px]">
            <thead>
              <tr>
                <th scope="col" className="text-left">{t('recent.colTime')}</th>
                <th scope="col" className="text-left">{t('recent.colActivity')}</th>
                <th scope="col" className="text-right">{t('recent.colDistance')}</th>
                <th scope="col" className="text-right">{t('recent.colPace')}</th>
                <th scope="col" className="text-right">{t('recent.colHr')}</th>
                <th scope="col" className="text-left">{t('recent.colSource')}</th>
              </tr>
            </thead>
            <tbody>
              {activities.map((activity) => (
                <tr key={activity.id} className="transition-colors hover:bg-surface-raised">
                  <td className="whitespace-nowrap text-caption text-ink-secondary tabular">
                    {timeZoneReady ? formatDateTimeInTimeZone(activity.started_at, timeZone) : EMPTY_VALUE}
                  </td>
                  <td>
                    <Link to={`/activities/${activity.id}`} className="font-medium text-ink hover:text-accent">
                      {activity.title || t('common.unnamedActivity')}
                    </Link>
                    <p className="mt-0.5 text-[11px] text-ink-muted">{activity.activity_type}</p>
                  </td>
                  <td className="text-right tabular font-medium text-ink">{formatDistanceMeters(activity.distance_m)}</td>
                  <td className="text-right tabular text-ink">{formatPace(activity.avg_pace_s_per_km)}</td>
                  <td className="text-right tabular text-ink">{formatHeartRate(activity.avg_hr)}</td>
                  <td className="text-caption text-ink-secondary">
                    {activity.sources.length ? activity.sources.map(formatSource).join(' / ') : '—'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}
