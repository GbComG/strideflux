/** 周复盘阅读卡：列出已归档复盘，点开看正文。
 *
 * 只读展示；生成动作由 Agent 的 `weekly_review_generate` 工具完成。
 */
import { useCallback, useEffect, useState } from 'react';
import { ApiError } from '../../api/client';
import { type ReviewDetail, getTrainingReview, listTrainingReviews } from '../../api/trainingAssets';
import { useI18n } from '../../i18n';

export default function ReviewsCard() {
  const { t } = useI18n();
  const [items, setItems] = useState<string[]>([]);
  const [detail, setDetail] = useState<ReviewDetail | null>(null);
  const [error, setError] = useState<ApiError | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    void (async () => {
      try {
        const result = await listTrainingReviews('weekly', { signal: controller.signal });
        setItems(result.items);
      } catch (cause) {
        if (!controller.signal.aborted) setError(ApiError.from(cause));
      }
    })();
    return () => controller.abort();
  }, []);

  const open = useCallback(async (reviewId: string) => {
    try {
      setDetail(await getTrainingReview('weekly', reviewId));
      setError(null);
    } catch (cause) {
      setError(ApiError.from(cause));
    }
  }, []);

  return (
    <section className="rounded-panel border border-line bg-surface p-4" aria-label={t('reviews.title')}>
      <h2 className="text-subtitle font-medium text-ink">{t('reviews.title')}</h2>
      {error && <p role="alert" className="mt-2 text-caption text-danger">{error.code}: {error.message}</p>}

      {items.length === 0 ? (
        <p className="mt-1 text-caption text-ink-secondary">{t('reviews.empty')}</p>
      ) : (
        <ul className="mt-2 space-y-1 text-caption">
          {items.map((reviewId) => (
            <li key={reviewId}>
              <button type="button" className="text-accent hover:text-accent-strong"
                onClick={() => void open(reviewId)}>
                {reviewId}
              </button>
            </li>
          ))}
        </ul>
      )}

      {detail && (
        <div className="mt-3 rounded-card border border-line bg-surface-sunken p-3">
          <div className="flex items-center justify-between">
            <h3 className="text-caption font-medium text-ink">{detail.review_id}</h3>
            <button type="button" className="text-caption text-ink-tertiary" onClick={() => setDetail(null)}>
              {t('reviews.close')}
            </button>
          </div>
          <pre className="mt-2 max-h-80 overflow-auto whitespace-pre-wrap break-words text-[12px] text-ink">
            {detail.markdown}
          </pre>
        </div>
      )}
    </section>
  );
}
