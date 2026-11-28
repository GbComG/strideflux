import type { ApiError } from '../api/client';
import StatusBadge from './StatusBadge';
import { useI18n } from '../i18n';

export interface TimeZoneBadgeProps {
  timeZone: string;
  fallback: boolean;
  loading?: boolean;
  error?: ApiError | null;
}

/**
 * 页面级时区标识：让用户知道当前时间按哪个时区展示。
 * 回退 UTC 时必须是可见状态，不能与正常时区混淆。
 */
export default function TimeZoneBadge({ timeZone, fallback, loading = false, error }: TimeZoneBadgeProps) {
  const { t } = useI18n();
  const label = loading
    ? t('common.timezone.loading')
    : fallback
      ? t('common.timezone.labelFallback', { timeZone })
      : t('common.timezone.label', { timeZone });
  const title = error
    ? t('common.timezone.errorTitle', { code: error.code, message: error.message })
    : fallback
      ? t('common.timezone.fallbackTitle')
      : t('common.timezone.okTitle', { timeZone });

  return (
    <span title={title} className="inline-flex">
      <StatusBadge variant={loading || fallback ? 'warning' : 'neutral'}>{label}</StatusBadge>
    </span>
  );
}
