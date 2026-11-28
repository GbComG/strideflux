import { Link } from 'react-router-dom';
import { useI18n } from '../i18n';

/** 404：未匹配任何路由；仍保留在应用外壳内，导航可用 */
export default function NotFoundPage() {
  const { t } = useI18n();
  return (
    <div className="flex min-h-[60vh] flex-col items-center justify-center text-center">
      <p className="tabular text-display font-semibold text-ink-muted">404</p>
      <h1 className="mt-2 text-title font-semibold text-ink">{t('notFoundPage.pageNotFound')}</h1>
      <p className="mt-2 max-w-md text-caption text-ink-secondary">
        {t('notFoundPage.addressDoesntMatchAny')}
      </p>
      <Link
        to="/"
        className="mt-5 rounded-control bg-accent px-4 py-2 text-caption font-medium text-on-accent transition-opacity hover:opacity-90"
      >
        {t('notFoundPage.backOverview')}
      </Link>
    </div>
  );
}


