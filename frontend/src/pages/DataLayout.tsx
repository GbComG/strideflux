import { NavLink, Outlet } from 'react-router-dom';
import { useI18n, type MessageKey } from '../i18n';

const TABS: ReadonlyArray<{ to: string; labelKey: MessageKey }> = [
  { to: '/data/sources', labelKey: 'dataLayout.tabSources' },
  { to: '/data/import', labelKey: 'dataLayout.tabImport' },
  { to: '/data/duplicates', labelKey: 'dataLayout.tabDuplicates' },
  { to: '/data/sync-jobs', labelKey: 'dataLayout.tabSyncJobs' },
];

/** 数据模块二级页签；一级导航保持“数据”单入口。当前页签用下划线强调，不用色块。 */
export default function DataLayout() {
  const { t } = useI18n();
  return (
    <div>
      <div
        className="-mx-1 mb-8 flex items-center gap-1 overflow-x-auto border-b border-line px-1"
        role="tablist"
        aria-label={t('dataLayout.tablistLabel')}
      >
        {TABS.map((tab) => (
          <NavLink
            key={tab.to}
            to={tab.to}
            role="tab"
            className={({ isActive }) =>
              `relative -mb-px whitespace-nowrap border-b-2 px-3 py-2.5 text-body transition-colors ${
                isActive
                  ? 'border-accent font-medium text-ink'
                  : 'border-transparent text-ink-secondary hover:text-ink'
              }`
            }
          >
            {({ isActive }) => <span aria-current={isActive ? 'page' : undefined}>{t(tab.labelKey)}</span>}
          </NavLink>
        ))}
      </div>
      <Outlet />
    </div>
  );
}
