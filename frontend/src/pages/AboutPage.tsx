import BrandMark from '../components/BrandMark';
import { useI18n } from '../i18n';

export default function AboutPage() {
  const { t } = useI18n();
  return (
    <section className="max-w-2xl space-y-5 py-4">
      <BrandMark size={72} />
      <header>
        <h1 className="text-title font-semibold text-ink">{t('app.documentTitle')}</h1>
        <p className="mt-2 text-body text-ink-secondary">{t('app.documentDescription')}</p>
      </header>
      <p className="text-body text-ink-secondary">{t('app.footer')}</p>
      <nav className="flex flex-wrap gap-x-5 gap-y-2" aria-label={t('app.about')}>
        <a className="text-body underline" href="/assets/legal/ACKNOWLEDGMENTS.md" download>
          {t('app.acknowledgments')}
        </a>
        <a className="text-body underline" href="/assets/legal/THIRD_PARTY_NOTICES.md" download>
          {t('app.licenses')}
        </a>
      </nav>
    </section>
  );
}
