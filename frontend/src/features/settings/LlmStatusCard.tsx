import { useState, type FormEvent } from 'react';
import Card from '../../components/Card';
import Skeleton from '../../components/Skeleton';
import StatusBadge from '../../components/StatusBadge';
import { useApi } from '../../hooks/useApi';
import {
  deleteModelSettings,
  getLlmPresets,
  getSettings,
  testModelConnection,
  updateModelSettings,
} from '../../api/settings';
import type { LlmConnectionTestResult } from '../../api/types';
import { useI18n, translate } from '../../i18n';

const INPUT = 'mt-1 block w-full rounded-control border border-line-strong bg-surface px-3 py-2 text-ink';

function validProviderAddress(address: string): boolean {
  try {
    const url = new URL(address);
    const loopback = ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname);
    return !url.username && !url.password && !url.search && !url.hash
      && (url.protocol === 'https:' || (loopback && url.protocol === 'http:'));
  } catch {
    return false;
  }
}

/** 连接测试结果 -> 展示文案（失败也给出可操作原因，且不含密钥） */
export function describeTestResult(result: LlmConnectionTestResult): { text: string; ok: boolean } {
  if (result.status === 'ok') {
    return { text: translate('llmStatusCard.connectedMs', { latency_ms: result.latency_ms, v2: result.model ? ` · ${result.model}` : '' }), ok: true };
  }
  return { text: translate('llmStatusCard.connectionFailed', { message: result.message }), ok: false };
}

export default function LlmStatusCard() {
  const { t } = useI18n();
  const { data, error, loading, reload } = useApi(() => getSettings(), []);
  const presets = useApi(() => getLlmPresets(), []);

  const [editing, setEditing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const [baseUrl, setBaseUrl] = useState('');
  const [model, setModel] = useState('');
  const [provider, setProvider] = useState('');
  const [testResult, setTestResult] = useState<LlmConnectionTestResult | null>(null);
  const [message, setMessage] = useState<{ text: string; error: boolean } | null>(null);

  const llm = data?.llm ?? null;
  const preferenceCount = data ? Object.keys(data.preferences ?? {}).length : 0;
  const presetList = presets.data?.presets ?? [];

  const beginEdit = () => {
    setBaseUrl(llm?.base_url ?? '');
    setModel(llm?.model ?? '');
    setProvider('');
    setTestResult(null);
    setMessage(null);
    setEditing(true);
  };

  const applyPreset = (id: string) => {
    setProvider(id);
    const preset = presetList.find((item) => item.id === id);
    if (!preset) return;
    if (preset.base_url) setBaseUrl(preset.base_url);
    if (preset.models.length > 0) setModel(preset.models[0]);
  };

  const handleSave = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const apiKey = String(new FormData(event.currentTarget).get('api_key') ?? '').trim();
    if (!validProviderAddress(baseUrl) || !model.trim()) {
      setMessage({ text: t('llmStatusCard.enterValidServiceAddress'), error: true });
      return;
    }
    const changedAddress = baseUrl.replace(/\/+$/, '') !== llm?.base_url?.replace(/\/+$/, '');
    if ((!llm?.api_key_configured || changedAddress) && !apiKey) {
      setMessage({ text: t('llmStatusCard.enterMatchingKeyWhen'), error: true });
      return;
    }

    setSaving(true);
    setMessage(null);
    try {
      await updateModelSettings({
        base_url: baseUrl.trim(),
        model: model.trim(),
        ...(apiKey ? { api_key: apiKey } : {}),
      });
      setEditing(false);
      setTestResult(null);
      setMessage({ text: t('llmStatusCard.modelConfigurationSavedTest'), error: false });
      reload();
    } catch {
      setMessage({ text: t('llmStatusCard.modelConfigurationWasNot'), error: true });
    } finally {
      setSaving(false);
    }
  };

  const handleTest = async () => {
    setTesting(true);
    setMessage(null);
    try {
      setTestResult(await testModelConnection());
    } catch {
      setMessage({ text: t('llmStatusCard.connectionTestRequestFailed'), error: true });
    } finally {
      setTesting(false);
    }
  };

  const handleDelete = async () => {
    setSaving(true);
    try {
      await deleteModelSettings();
      setConfirmingDelete(false);
      setTestResult(null);
      setMessage({ text: t('llmStatusCard.modelConfigurationDeletedLocal'), error: false });
      reload();
    } catch {
      setMessage({ text: t('llmStatusCard.deleteFailedPleaseTry'), error: true });
    } finally {
      setSaving(false);
    }
  };

  return (
    <Card
      title={t('llmStatusCard.modelConnection')}
      description={t('llmStatusCard.setModelServiceAgent')}
    >
      {loading ? (
        <Skeleton lines={3} />
      ) : error ? (
        <div className="rounded-panel border border-danger/30 bg-danger-soft p-4">
          <p className="text-body font-medium text-danger">{t('llmStatusCard.failedLoadModelConfiguration')}</p>
          <p className="mt-1 text-caption text-ink-secondary">
            {error.code} · {error.message}
          </p>
          <button
            type="button"
            onClick={reload}
            className="mt-3 rounded-control border border-line-strong bg-surface px-3 py-1.5 text-caption text-ink"
          >
            {t('common.retry')}
          </button>
        </div>
      ) : (
        <div className="space-y-3">
          <div className="flex flex-wrap items-center gap-2">
            {llm?.api_key_configured ? (
              <StatusBadge variant="success">{t('llmStatusCard.keyConfigured')}</StatusBadge>
            ) : (
              <StatusBadge variant="neutral">{t('llmStatusCard.noKeyConfigured')}</StatusBadge>
            )}
            {testResult ? (
              <StatusBadge variant={testResult.status === 'ok' ? 'success' : 'warning'}>
                {testResult.status === 'ok' ? t('llmStatusCard.connectionOk') : t('llmStatusCard.connectionError')}
              </StatusBadge>
            ) : (
              <StatusBadge variant="neutral">{t('llmStatusCard.connectionNotTested')}</StatusBadge>
            )}
            <span className="text-caption text-ink-secondary">
              {llm?.model ? t('llmStatusCard.model', { model: llm.model }) : t('llmStatusCard.noModelSelectedYet')}
            </span>
          </div>

          {llm?.root_key_configured === false ? (
            <p role="alert" className="rounded-panel border border-warning/40 bg-warning-soft p-3 text-caption text-ink">
              {t('llmStatusCard.localCredentialsNotInitialized')}
            </p>
          ) : null}

          <dl className="grid grid-cols-1 gap-3 text-caption sm:grid-cols-2">
            <div>
              <dt className="text-ink-muted">Base URL</dt>
              <dd className="mt-1 break-all font-mono text-ink">{llm?.base_url ?? '—'}</dd>
            </div>
            <div>
              <dt className="text-ink-muted">{t('llmStatusCard.temperatureMaxTokens')}</dt>
              <dd className="mt-1 tabular text-ink">
                {llm && llm.temperature !== null ? llm.temperature : '—'}
                {' / '}
                {llm && llm.max_tokens !== null ? llm.max_tokens : '—'}
              </dd>
            </div>
          </dl>

          <p className="border-t border-line pt-3 text-[11px] text-ink-muted">
            {t('llmStatusCard.apiKeysShowConfiguration', { v1: preferenceCount > 0 ? t('llmStatusCard.savedUiPreferences', { preferenceCount }) : t('llmStatusCard.noExtraUiPreferences') })}
          </p>

          {editing ? (
            <form onSubmit={handleSave} className="space-y-3">
              {presetList.length > 0 ? (
                <div className="space-y-1">
                  <label htmlFor="llm-provider" className="block text-caption">{t('llmStatusCard.modelProvider')}</label>
                  <select
                    id="llm-provider"
                    value={provider}
                    onChange={(event) => applyPreset(event.target.value)}
                    disabled={saving}
                    className={INPUT}
                  >
                    <option value="">{t('llmStatusCard.enterManually')}</option>
                    {presetList.map((preset) => (
                      <option key={preset.id} value={preset.id}>{preset.label}</option>
                    ))}
                  </select>
                </div>
              ) : null}
              <div className="space-y-1">
                <label htmlFor="llm-base-url" className="block text-caption">{t('llmStatusCard.modelServiceUrl')}</label>
                <input id="llm-base-url" name="base_url" type="url" required maxLength={512} className={INPUT}
                  value={baseUrl} onChange={(event) => setBaseUrl(event.target.value)}
                  placeholder="https://api.example.com/v1" disabled={saving} />
              </div>
              <div className="space-y-1">
                <label htmlFor="llm-model" className="block text-caption">{t('llmStatusCard.modelName')}</label>
                <input id="llm-model" name="model" required maxLength={128} className={INPUT}
                  value={model} onChange={(event) => setModel(event.target.value)}
                  list="llm-model-options" disabled={saving} />
                <datalist id="llm-model-options">
                  {(presetList.find((item) => item.id === provider)?.models ?? []).map((name) => (
                    <option key={name} value={name} />
                  ))}
                </datalist>
              </div>
              <div className="space-y-1">
                <label htmlFor="llm-api-key" className="block text-caption">{t('llmStatusCard.modelServiceKey')}</label>
                <input id="llm-api-key" name="api_key" type="password" autoComplete="new-password"
                  className={INPUT} disabled={saving} />
                <span className="block text-[11px] text-ink-muted">
                  {t('llmStatusCard.leaveBlankWhenEditing')}
                </span>
              </div>
              <div className="flex gap-2">
                <button type="submit" disabled={saving}
                  className="rounded-control bg-accent px-3 py-1.5 text-caption text-on-accent">
                  {saving ? t('common.saving') : t('llmStatusCard.saveModelConfiguration')}
                </button>
                <button type="button" disabled={saving} onClick={() => { setEditing(false); setMessage(null); }}
                  className="rounded-control border border-line-strong px-3 py-1.5 text-caption">
                  {t('common.cancel')}
                </button>
              </div>
            </form>
          ) : (
            <div className="flex flex-wrap gap-2">
              <button type="button" onClick={beginEdit}
                className="rounded-control border border-line-strong px-3 py-1.5 text-caption">
                {llm?.api_key_configured ? t('llmStatusCard.editModelConfiguration') : t('llmStatusCard.setUpModel')}
              </button>
              <button type="button" onClick={handleTest} disabled={testing || !llm?.api_key_configured}
                className="rounded-control border border-line-strong px-3 py-1.5 text-caption disabled:opacity-50">
                {testing ? t('llmStatusCard.testing') : t('llmStatusCard.testConnection')}
              </button>
              {confirmingDelete ? (
                <>
                  <button type="button" onClick={handleDelete} disabled={saving}
                    className="rounded-control border border-danger/50 bg-danger-soft px-3 py-1.5 text-caption text-danger">
                    {t('llmStatusCard.confirmDelete')}
                  </button>
                  <button type="button" onClick={() => setConfirmingDelete(false)} disabled={saving}
                    className="rounded-control border border-line-strong px-3 py-1.5 text-caption">
                    {t('llmStatusCard.cancelDelete')}
                  </button>
                </>
              ) : (
                <button type="button" onClick={() => setConfirmingDelete(true)}
                  disabled={!llm?.api_key_configured && !llm?.base_url}
                  className="rounded-control border border-line-strong px-3 py-1.5 text-caption disabled:opacity-50">
                  {t('llmStatusCard.deleteConfiguration')}
                </button>
              )}
            </div>
          )}

          {confirmingDelete ? (
            <p role="alertdialog" className="text-caption text-ink-secondary">
              {t('llmStatusCard.deletingClearsBaseUrl')}
            </p>
          ) : null}

          {testResult ? (
            <p role="status" className="text-caption text-ink">
              {describeTestResult(testResult).text}
            </p>
          ) : null}
        </div>
      )}
      {message && (
        <p role={message.error ? 'alert' : 'status'} className="mt-3 text-caption">
          {message.text}
        </p>
      )}
    </Card>
  );
}
