import type { ReactNode } from 'react';
import Card from './Card';
import Skeleton from './Skeleton';
import EmptyState from './EmptyState';
import { useI18n } from '../i18n';

export interface ChartCardProps {
  title: string;
  description?: string;
  eyebrow?: string;
  /** 图表区域高度（px） */
  height?: number;
  loading?: boolean;
  /** 无数据时必须为 true，展示显式空态而不是空画布 */
  empty?: boolean;
  emptyTitle?: string;
  emptyHint?: string;
  /** 右上角操作 */
  actions?: ReactNode;
  children?: ReactNode;
}

/** 图表容器：统一标题、加载态与空态，图表本身由 charts/ 封装提供 */
export default function ChartCard({
  title,
  description,
  eyebrow,
  height = 320,
  loading = false,
  empty = false,
  emptyTitle,
  emptyHint,
  actions,
  children,
}: ChartCardProps) {
  const { t } = useI18n();
  let body: ReactNode;
  if (loading) {
    body = <Skeleton lines={4} />;
  } else if (empty) {
    body = (
      <EmptyState
        title={emptyTitle ?? t('common.chart.emptyTitle')}
        description={t('common.chart.emptyDescription')}
        hint={emptyHint}
        compact
      />
    );
  } else {
    body = children;
  }

  return (
    <Card title={title} description={description} eyebrow={eyebrow} actions={actions} padding="md">
      <div style={{ minHeight: height }}>{body}</div>
    </Card>
  );
}
