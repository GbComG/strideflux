import { useMemo } from 'react';
import type { ApiError } from '../../api/client';
import type { ActivityStream } from '../../api/types';
import EChart from '../../charts/EChart';
import { buildStreamChartOption, streamHasValues, type StreamKind } from '../../charts/streamChart';
import Card from '../../components/Card';
import EmptyState from '../../components/EmptyState';
import Skeleton from '../../components/Skeleton';
import { useChartPalette } from '../../theme/useChartPalette';
import { useI18n, translate } from '../../i18n';

export interface ActivityStreamCardProps {
  kind: StreamKind;
  title: string;
  description: string;
  data: ActivityStream | null;
  loading: boolean;
  error: ApiError | null;
  onRetry: () => void;
}

/** 空态文案在渲染期按当前语言解析（不在模块加载时冻结语言）。 */
function emptyTextFor(kind: StreamKind): { title: string; desc: string } {
  const table: Record<StreamKind, { title: string; desc: string }> = {
    hr: { title: translate('stream.empty.hrTitle'), desc: translate('stream.empty.hrDesc') },
    pace: { title: translate('stream.empty.paceTitle'), desc: translate('stream.empty.paceDesc') },
    elev: { title: translate('stream.empty.elevTitle'), desc: translate('stream.empty.elevDesc') },
    cadence: { title: translate('stream.empty.cadenceTitle'), desc: translate('stream.empty.cadenceDesc') },
  };
  return table[kind];
}

/** 逐点曲线卡：只在后端有采样值时绘图，否则显式空态；不插值、不伪造。 */
export default function ActivityStreamCard({
  kind,
  title,
  description,
  data,
  loading,
  error,
  onRetry,
}: ActivityStreamCardProps) {
  const { t, locale } = useI18n();
  const points = data?.points ?? [];
  const hasValues = streamHasValues(points);
  const palette = useChartPalette();
  const option = useMemo(
    () => buildStreamChartOption(kind, points, palette),
    [kind, points, palette, locale],
  );

  return (
    <Card
      title={title}
      description={description}
      actions={
        data && data.original_points > 0 ? (
          <span className="font-mono text-[11px] text-ink-muted">{t('activityStreamCard.pointsCount', { original_points: data.original_points })}</span>
        ) : null
      }
    >
      {loading ? (
        <Skeleton lines={5} />
      ) : error ? (
        <div className="rounded-panel border border-danger/30 bg-danger-soft p-4">
          <p className="text-body font-medium text-danger">{t('stream.loadFailed', { title })}</p>
          <p className="mt-1 text-caption text-ink-secondary">
            {error.code} · {error.message}
          </p>
          <button
            type="button"
            onClick={onRetry}
            className="mt-3 rounded-control border border-line-strong bg-surface px-3 py-1.5 text-caption text-ink"
          >
            {t('common.retry')}
          </button>
        </div>
      ) : hasValues ? (
        <>
          <EChart option={option} height={220} ariaLabel={title} />
          <p className="mt-2 text-[11px] text-ink-muted">
            {t('activityStreamCard.samplesCaption', { length: points.length, v2: data?.original_points ?? 0, v3: data?.sampled ? t('activityDetail.sampledSuffix') : '' })}
          </p>
        </>
      ) : (
        <EmptyState
          title={emptyTextFor(kind).title}
          description={emptyTextFor(kind).desc}
          hint={t('stream.emptyHint')}
          compact
        />
      )}
    </Card>
  );
}
