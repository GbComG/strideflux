import StatusBadge from './StatusBadge';
import { useI18n } from '../i18n';

export interface PeriodBadgeProps {
  partial: boolean;
  /** 可选：显示“截至本地时间” */
  asOfLocal?: string;
  timezone?: string;
}

/** 周期状态徽标：部分周期使用 warning，而不是把未结束周期当作完整结果。 */
export default function PeriodBadge({ partial, asOfLocal, timezone }: PeriodBadgeProps) {
  const { t } = useI18n();
  if (!partial) {
    return <StatusBadge variant="neutral">{t('common.period.complete')}</StatusBadge>;
  }
  return (
    <StatusBadge variant="warning" dot>
      {asOfLocal && timezone
        ? t('common.period.partialAsOf', { asOf: asOfLocal, timezone })
        : t('common.period.partial')}
    </StatusBadge>
  );
}
