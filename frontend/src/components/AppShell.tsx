import { useEffect, useRef, useState } from 'react';
import { Link, NavLink, Outlet, useLocation } from 'react-router-dom';
import { getHealth } from '../api/system';
import { useApi } from '../hooks/useApi';
import FirstRunGate from '../features/onboarding/FirstRunGate';
import type { HealthResponse } from '../api/types';
import { useI18n, type MessageKey } from '../i18n';
import BrandMark from './BrandMark';
import { QuickPreferenceControls } from './PreferenceControls';

type IconName = 'overview' | 'activities' | 'analysis' | 'agent' | 'data' | 'settings';

interface NavItem {
  to: string;
  labelKey: MessageKey;
  icon: IconName;
  end?: boolean;
  /** 子路由也算激活（数据模块的四个页签） */
  matchPrefix?: string;
}

/** 六项一级入口（顺序固定）。 */
const NAV_ITEMS: NavItem[] = [
  { to: '/', labelKey: 'nav.overview', icon: 'overview', end: true },
  { to: '/activities', labelKey: 'nav.activities', icon: 'activities' },
  { to: '/analysis', labelKey: 'nav.analysis', icon: 'analysis' },
  { to: '/agent', labelKey: 'nav.agent', icon: 'agent' },
  { to: '/data/sources', labelKey: 'nav.data', icon: 'data', matchPrefix: '/data' },
  { to: '/settings', labelKey: 'nav.settings', icon: 'settings' },
];

function Icon({ name }: { name: IconName }) {
  const common = {
    width: 19,
    height: 19,
    viewBox: '0 0 24 24',
    fill: 'none',
    stroke: 'currentColor',
    strokeWidth: 1.7,
    strokeLinecap: 'round' as const,
    strokeLinejoin: 'round' as const,
    'aria-hidden': true,
  };
  if (name === 'overview') {
    return (
      <svg {...common}>
        <path d="M3.5 13.5a8.5 8.5 0 1 1 17 0" />
        <path d="m12 13.5 4-4.5" />
        <path d="M3.5 18.5h17" />
      </svg>
    );
  }
  if (name === 'activities') {
    return (
      <svg {...common}>
        <path d="M8 6h12M8 12h12M8 18h8" />
        <path d="M3.5 6h.5M3.5 12h.5M3.5 18h.5" strokeWidth="2.4" />
      </svg>
    );
  }
  if (name === 'analysis') {
    return (
      <svg {...common}>
        <path d="M4 19.5V4.5M4 19.5h16" />
        <path d="m7.5 14.5 3.5-4 3 2.5 5-6.5" />
      </svg>
    );
  }
  if (name === 'agent') {
    return (
      <svg {...common}>
        <path d="M12 3.5 13.9 9l5.6 1.9-5.6 1.9L12 18.5l-1.9-5.7L4.5 10.9 10.1 9z" />
        <path d="M18.5 16.5v4M16.5 18.5h4" />
      </svg>
    );
  }
  if (name === 'data') {
    return (
      <svg {...common}>
        <ellipse cx="12" cy="5.5" rx="7" ry="2.5" />
        <path d="M5 5.5v6c0 1.4 3.1 2.5 7 2.5s7-1.1 7-2.5v-6M5 11.5v6c0 1.4 3.1 2.5 7 2.5s7-1.1 7-2.5v-6" />
      </svg>
    );
  }
  return (
    <svg {...common}>
      <path d="M4 7h10M18 7h2M4 17h4M12 17h8" />
      <circle cx="16" cy="7" r="2" />
      <circle cx="10" cy="17" r="2" />
    </svg>
  );
}

function NavList({ onNavigate, collapsed = false }: { onNavigate?: () => void; collapsed?: boolean }) {
  const { t } = useI18n();
  const location = useLocation();
  return (
    <nav className="flex flex-col gap-0.5 px-3" aria-label={t('nav.main')}>
      {NAV_ITEMS.map((item) => {
        const label = t(item.labelKey);
        const prefixActive = item.matchPrefix ? location.pathname.startsWith(item.matchPrefix) : false;
        return (
          <NavLink
            key={item.to}
            to={item.to}
            end={item.end}
            onClick={onNavigate}
            data-tip={collapsed ? label : undefined}
            aria-label={label}
            className={({ isActive }) => {
              const active = isActive || prefixActive;
              return `group relative flex h-10 items-center gap-3 rounded-control px-3 text-body transition-colors duration-150 ${
                collapsed ? 'max-[1180px]:justify-center max-[1180px]:px-0' : ''
              } ${active ? 'bg-surface-raised font-medium text-ink' : 'text-ink-secondary hover:bg-surface-raised/60 hover:text-ink'}`;
            }}
          >
            {({ isActive }) => {
              const active = isActive || prefixActive;
              return (
                <>
                  {active ? (
                    <span className="absolute -left-3 top-1/2 h-5 w-[3px] -translate-y-1/2 rounded-r-full bg-accent" aria-hidden="true" />
                  ) : null}
                  <span className={active ? 'text-ink' : 'text-ink-muted group-hover:text-ink-secondary'}>
                    <Icon name={item.icon} />
                  </span>
                  <span className={collapsed ? 'hidden truncate min-[1181px]:inline' : 'inline truncate'}>{label}</span>
                </>
              );
            }}
          </NavLink>
        );
      })}
    </nav>
  );
}

function HealthIndicator() {
  const { t } = useI18n();
  const { data, error, loading } = useApi<HealthResponse>(() => getHealth(), []);
  let dot = 'bg-success';
  let label = t('healthDot.connected');
  if (loading) {
    dot = 'animate-pulse bg-neutral';
    label = t('healthDot.checking');
  } else if (error || data?.status === 'degraded') {
    dot = 'bg-warning';
    label = t('healthDot.degraded');
  }
  return (
    <span className="inline-flex items-center gap-2 rounded-full border border-line px-2.5 py-1" title={label}>
      <span className={`h-1.5 w-1.5 rounded-full ${dot}`} aria-label={label} role="img" />
      <span className="hidden text-[11px] text-ink-muted lg:inline">{label}</span>
    </span>
  );
}

const PAGE_LABEL_KEYS: Record<string, MessageKey> = {
  '/': 'nav.crumbs.overview',
  '/activities': 'nav.crumbs.activities',
  '/analysis': 'nav.crumbs.analysis',
  '/agent': 'nav.crumbs.agent',
  '/data/sources': 'nav.crumbs.dataSources',
  '/data/import': 'nav.crumbs.dataImport',
  '/data/duplicates': 'nav.crumbs.dataDuplicates',
  '/data/sync-jobs': 'nav.crumbs.dataSyncJobs',
  '/settings': 'nav.crumbs.settings',
  '/about': 'app.about',
  '/welcome': 'nav.crumbs.welcome',
  '/training-plans': 'nav.crumbs.trainingPlans',
};

function currentPageLabelKey(pathname: string): MessageKey {
  if (PAGE_LABEL_KEYS[pathname]) return PAGE_LABEL_KEYS[pathname];
  if (pathname.startsWith('/activities/')) return 'nav.crumbs.activityDetail';
  if (pathname.startsWith('/training-plans/')) return 'nav.crumbs.trainingPlans';
  return 'nav.crumbs.overview';
}

/**
 * 应用外壳：侧栏 232/76 + 移动抽屉 + 顶栏 + 内容区。
 * 侧栏比画布再暗一档（深色）/ 再灰一档（浅色），靠明度分层而不是色块。
 */
export default function AppShell() {
  const { t } = useI18n();
  const [drawerOpen, setDrawerOpen] = useState(false);
  const location = useLocation();
  const drawerRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!drawerOpen) return;
    const handleKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setDrawerOpen(false);
    };
    window.addEventListener('keydown', handleKey);
    drawerRef.current?.querySelector<HTMLElement>('a,button')?.focus();
    return () => window.removeEventListener('keydown', handleKey);
  }, [drawerOpen]);

  return (
    <div className="flex min-h-screen text-ink">
      <aside className="sticky top-0 hidden h-screen w-[76px] shrink-0 flex-col border-r border-line bg-sidebar min-[821px]:flex min-[1181px]:w-[232px]">
        <div className="flex items-center gap-3 px-5 pb-6 pt-6 max-[1180px]:justify-center max-[1180px]:px-2">
          <BrandMark />
          <div className="min-w-0 max-[1180px]:hidden">
            <p className="truncate font-[family-name:var(--font-display)] text-[15px] font-semibold leading-tight tracking-[-0.01em]">
              {t('app.brandName')}
            </p>
            <p className="mt-0.5 truncate text-[11px] text-ink-muted">{t('app.brandTagline')}</p>
          </div>
        </div>
        <NavList collapsed />
        <div className="mt-auto px-5 py-5 text-[11px] leading-relaxed text-ink-muted max-[1180px]:px-2 max-[1180px]:text-center">
          <p className="max-[1180px]:hidden">{t('app.dataFromBackend')}</p>
          <span className="hidden h-1.5 w-1.5 rounded-full bg-success max-[1180px]:inline-block" aria-hidden="true" />
        </div>
      </aside>

      {drawerOpen ? (
        <div className="fixed inset-0 z-40 min-[821px]:hidden">
          <button
            type="button"
            aria-label={t('nav.closeMenu')}
            className="absolute inset-0 bg-scrim"
            onClick={() => setDrawerOpen(false)}
          />
          <div
            ref={drawerRef}
            className="rd-enter relative flex h-full w-[280px] flex-col border-r border-line bg-sidebar py-5"
            role="dialog"
            aria-modal="true"
            aria-label={t('nav.main')}
          >
            <div className="mb-6 flex items-center gap-3 px-5">
              <BrandMark />
              <p className="font-[family-name:var(--font-display)] text-[15px] font-semibold">{t('app.brandName')}</p>
            </div>
            <NavList onNavigate={() => setDrawerOpen(false)} />
          </div>
        </div>
      ) : null}

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-30 flex h-14 items-center justify-between gap-3 border-b border-line bg-canvas/85 px-4 backdrop-blur-md md:px-6 min-[1181px]:px-10">
          <div className="flex min-w-0 items-center gap-3">
            <button
              type="button"
              className="rd-btn rd-btn-secondary min-[821px]:hidden"
              onClick={() => setDrawerOpen(true)}
              aria-label={t('nav.openMenu')}
              aria-expanded={drawerOpen}
            >
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" aria-hidden="true">
                <path d="M4 7h16M4 12h16M4 17h10" />
              </svg>
              {t('nav.menu')}
            </button>
            <span className="truncate text-caption font-medium text-ink-secondary">{t(currentPageLabelKey(location.pathname))}</span>
          </div>
          <div className="flex items-center gap-2">
            <HealthIndicator />
            <span className="mx-1 h-5 w-px bg-line" aria-hidden="true" />
            <QuickPreferenceControls />
          </div>
        </header>

        <main className="mx-auto w-full max-w-[1560px] flex-1 px-4 pb-12 pt-8 md:px-6 min-[1181px]:px-10">
          <FirstRunGate>
            <Outlet />
          </FirstRunGate>
        </main>

        <footer className="border-t border-line px-4 py-4 text-[11px] text-ink-muted md:px-6 min-[1181px]:px-10">
          {t('app.footer')} <Link className="ml-2 underline" to="/about">{t('app.about')}</Link>
        </footer>
      </div>
    </div>
  );
}
