import { useState } from 'react';
import PageHeader from '../components/PageHeader';
import Card from '../components/Card';
import CurrencySettingsCard from '../features/settings/CurrencySettingsCard';
import StatusBadge from '../components/StatusBadge';
import Skeleton from '../components/Skeleton';
import { useToast } from '../components/Toast';
import { getApiBaseUrl, ApiError } from '../api/client';
import { getHealth, getVersion } from '../api/system';
import { useApi } from '../hooks/useApi';
import ProfileBaselineCard from '../features/settings/ProfileBaselineCard';
import ModelLibraryCard from '../features/settings/ModelLibraryCard';
import ModelRoutingCard from '../features/settings/ModelRoutingCard';
import type { VersionResponse } from '../api/types';
import { useI18n } from '../i18n';

/**
 * 系统设置：后端连接自检 + 身体指标/心率基线编辑（GET/PUT /profile/me）。
 * 模型配置复用系统设置接口，后端只读回模型与密钥状态。
 */
export default function SettingsPage() {
  const { t } = useI18n();
  const { push } = useToast();
  const [checking, setChecking] = useState(false);
  const [modelRevision, setModelRevision] = useState(0);
  const [lastResult, setLastResult] = useState<string | null>(null);

  const versionState = useApi<VersionResponse>(() => getVersion(), []);

  const runConnectionCheck = async () => {
    setChecking(true);
    try {
      const health = await getHealth();
      const summary = `status=${health.status} · db=${health.db} · version=${health.version} · migration=${health.migration}`;
      setLastResult(summary);
      push('settingsPage.backendConnected', 'success', { summary });
    } catch (cause) {
      const error = ApiError.from(cause);
      const summary = `${error.code} · HTTP ${error.network ? t('health.noResponse') : error.http_status} · ${error.message}`;
      setLastResult(summary);
      push('settingsPage.backendNotConnected', 'danger', { summary });
    } finally {
      setChecking(false);
    }
  };

  const version = versionState.data;

  return (
    <div>
      <PageHeader
        title={t('settingsPage.systemSettings')}
        description={t('settingsPage.setUpYourProfile')}
        badge={<StatusBadge variant="neutral">{t('settingsPage.localSettings')}</StatusBadge>}
      />

      <div className="space-y-5">
        <Card title={t('settingsPage.runtimeEnvironment')} description={t('settingsPage.buildTimeFrontendInfo')}>
          <dl className="grid grid-cols-1 gap-3 text-caption sm:grid-cols-2 xl:grid-cols-4">
            <div>
              <dt className="text-ink-muted">{t('settingsPage.apiBaseUrl')}</dt>
              <dd className="mt-1 font-mono text-ink">{getApiBaseUrl()}</dd>
            </div>
            <div>
              <dt className="text-ink-muted">{t('settingsPage.backendVersion')}</dt>
              <dd className="mt-1 font-mono text-ink">
                {version ? `${t('app.brandName')} ${version.version} · ${version.env}` : versionState.loading ? t('activities.loadingCount') : '—'}
              </dd>
            </div>
            <div>
              <dt className="text-ink-muted">{t('settingsPage.runtimeContract')}</dt>
              <dd className="mt-1 font-mono text-ink">
                {version ? `Python ${version.python}` : versionState.loading ? t('activities.loadingCount') : '—'}
              </dd>
              {version ? <dd className="mt-0.5 font-mono text-[11px] text-ink-muted">{version.contract}</dd> : null}
            </div>
            <div>
              <dt className="text-ink-muted">{t('settingsPage.frontendVersion')}</dt>
              <dd className="mt-1 font-mono text-ink">runnerdata-frontend 1.0.0</dd>
            </div>
          </dl>
          <p className="mt-3 border-t border-line pt-3 text-[11px] text-ink-muted">
            {t('settingsPage.proxyDevelopmentApi127')}
          </p>
        </Card>

        <Card
          title={t('settingsPage.backendConnectionCheck')}
          description={t('settingsPage.sendsOneRealRequest')}
          actions={
            <button
              type="button"
              onClick={runConnectionCheck}
              disabled={checking}
              className="rounded-control bg-accent px-3 py-1.5 text-caption font-medium text-on-accent transition-opacity hover:opacity-90 disabled:opacity-50"
            >
              {checking ? t('settingsPage.checking') : t('settingsPage.checkNow')}
            </button>
          }
        >
          {checking ? (
            <Skeleton lines={2} className="max-w-md" />
          ) : lastResult ? (
            <p className="break-all font-mono text-caption text-ink">{lastResult}</p>
          ) : (
            <p className="text-caption text-ink-muted">{t('settingsPage.notCheckedYet')}</p>
          )}
        </Card>

        <ProfileBaselineCard />
        <CurrencySettingsCard onChange={() => setModelRevision((value) => value + 1)} />

        <ModelLibraryCard libraryRevision={modelRevision} onChange={() => setModelRevision((value) => value + 1)} />
        <ModelRoutingCard libraryRevision={modelRevision} onChange={() => setModelRevision((value) => value + 1)} />
      </div>
    </div>
  );
}
