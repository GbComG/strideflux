import { LOCALES, useI18n, type Locale } from '../i18n';
import { THEMES, useTheme, type ThemeName } from '../theme/store';

/** 切换主题时短暂启用颜色过渡，避免硬切；不影响布局。 */
function withThemeTransition(apply: () => void) {
  const root = document.documentElement;
  const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
  if (!reduced) root.classList.add('theme-transition');
  apply();
  if (!reduced) window.setTimeout(() => root.classList.remove('theme-transition'), 260);
}

const LOCALE_SHORT: Record<Locale, string> = { 'zh-CN': '中', 'en-US': 'EN' };
/** 语言名称以“该语言自身”书写（原生名，不随界面语言变化） */
const LOCALE_NATIVE: Record<Locale, string> = { 'zh-CN': '简体中文', 'en-US': 'English' };

function SunIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" aria-hidden="true">
      <circle cx="12" cy="12" r="4" />
      <path d="M12 2.5v2M12 19.5v2M4.6 4.6l1.4 1.4M18 18l1.4 1.4M2.5 12h2M19.5 12h2M4.6 19.4 6 18M18 6l1.4-1.4" />
    </svg>
  );
}

function MoonIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5Z" />
    </svg>
  );
}

/** 顶栏紧凑版：图标按钮切换主题 + 语言短码切换 */
export function QuickPreferenceControls() {
  const { theme, setTheme } = useTheme();
  const { t, locale, setLocale } = useI18n();
  const nextTheme: ThemeName = theme === 'dark' ? 'light' : 'dark';
  const nextLocale: Locale = locale === 'zh-CN' ? 'en-US' : 'zh-CN';
  return (
    <div className="flex items-center gap-1">
      <button
        type="button"
        className="rd-btn rd-btn-ghost h-8 w-8 min-h-0 p-0"
        onClick={() => withThemeTransition(() => setTheme(nextTheme))}
        aria-label={theme === 'dark' ? t('prefs.switchToLight') : t('prefs.switchToDark')}
        title={theme === 'dark' ? t('prefs.switchToLight') : t('prefs.switchToDark')}
        data-testid="theme-toggle"
      >
        {theme === 'dark' ? <SunIcon /> : <MoonIcon />}
      </button>
      <button
        type="button"
        className="rd-btn rd-btn-ghost h-8 min-h-0 px-2 font-semibold"
        onClick={() => setLocale(nextLocale)}
        aria-label={`${t('prefs.language')}: ${LOCALE_NATIVE[nextLocale]}`}
        title={LOCALE_NATIVE[nextLocale]}
        lang={nextLocale}
        data-testid="locale-toggle"
      >
        {LOCALE_SHORT[nextLocale]}
      </button>
    </div>
  );
}

/** 设置页完整版：分段控件 */
export function PreferenceSegments() {
  const { theme, setTheme } = useTheme();
  const { t, locale, setLocale } = useI18n();
  const themeLabel: Record<ThemeName, string> = { dark: t('prefs.themeDark'), light: t('prefs.themeLight') };
  return (
    <div className="grid gap-5 sm:grid-cols-2">
      <div>
        <p className="rd-eyebrow mb-2">{t('prefs.theme')}</p>
        <div className="rd-segment" role="group" aria-label={t('prefs.theme')}>
          {THEMES.map((name) => (
            <button
              key={name}
              type="button"
              aria-pressed={theme === name}
              onClick={() => withThemeTransition(() => setTheme(name))}
              className="inline-flex items-center gap-1.5"
            >
              {name === 'dark' ? <MoonIcon /> : <SunIcon />}
              {themeLabel[name]}
            </button>
          ))}
        </div>
      </div>
      <div>
        <p className="rd-eyebrow mb-2">{t('prefs.language')}</p>
        <div className="rd-segment" role="group" aria-label={t('prefs.language')}>
          {LOCALES.map((name) => (
            <button key={name} type="button" lang={name} aria-pressed={locale === name} onClick={() => setLocale(name)}>
              {LOCALE_NATIVE[name]}
            </button>
          ))}
        </div>
      </div>
    </div>
  );
}
