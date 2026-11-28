import { useEffect, useState, type FormEvent } from 'react';
import Card from '../../components/Card';
import StatusBadge from '../../components/StatusBadge';
import { getLlmPresets, testModelConnection, updateModelSettings } from '../../api/settings';
import type { LlmConnectionTestResult, LlmProviderPreset } from '../../api/types';
import { useI18n } from '../../i18n';

const INPUT = 'mt-1 block w-full rounded-control border border-line-strong bg-surface px-3 py-2 text-ink';

export interface ModelSetupWizardProps {
  /** 配置并（可选）测试完成后的回调 */
  onDone: () => void;
  /** 用户选择稍后配置：不得阻断本地功能 */
  onSkip: () => void;
}

type Step = 'provider' | 'credentials' | 'result';

function validAddress(address: string): boolean {
  try {
    const url = new URL(address);
    const loopback = ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname);
    return !url.username && !url.password && !url.search && !url.hash
      && (url.protocol === 'https:' || (loopback && url.protocol === 'http:'));
  } catch {
    return false;
  }
}

/** 首次模型配置向导：选供应商 → 填地址/模型/密钥 → 保存 → 测试连接。 */
export default function ModelSetupWizard({ onDone, onSkip }: ModelSetupWizardProps) {
  const { t } = useI18n();
  const [presets, setPresets] = useState<LlmProviderPreset[]>([]);
  const [step, setStep] = useState<Step>('provider');
  const [provider, setProvider] = useState('');
  const [baseUrl, setBaseUrl] = useState('');
  const [model, setModel] = useState('');
  const [apiKey, setApiKey] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<LlmConnectionTestResult | null>(null);

  useEffect(() => {
    let cancelled = false;
    getLlmPresets()
      .then((data) => { if (!cancelled) setPresets(data.presets); })
      .catch(() => { if (!cancelled) setPresets([]); });
    return () => { cancelled = true; };
  }, []);

  const choosePreset = (preset: LlmProviderPreset) => {
    setProvider(preset.id);
    setBaseUrl(preset.base_url);
    setModel(preset.models[0] ?? '');
    setError(null);
    setStep('credentials');
  };

  const save = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!validAddress(baseUrl) || !model.trim() || !apiKey.trim()) {
      setError(t('modelSetupWizard.enterValidServiceUrl'));
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await updateModelSettings({ base_url: baseUrl.trim(), model: model.trim(), api_key: apiKey.trim() });
      // 保存成功后再测试：测试用的是后端已保存的配置，不是表单里的草稿。
      const tested = await testModelConnection();
      setResult(tested);
      setStep('result');
    } catch {
      setError(t('modelSetupWizard.saveFailedMakeSure'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card
      title={t('modelSetupWizard.firstTimeModelSetup')}
      description={t('modelSetupWizard.configureLlmServiceAgent')}
    >
      {step === 'provider' ? (
        <div className="space-y-3">
          <p className="text-caption text-ink-secondary">
            {t('modelSetupWizard.chooseModelProviderList')}
          </p>
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            {presets.map((preset) => (
              <button key={preset.id} type="button" onClick={() => choosePreset(preset)}
                className="rounded-panel border border-line-strong bg-surface p-3 text-left hover:border-accent">
                <span className="block text-body text-ink">{preset.label}</span>
                <span className="mt-1 block break-all font-mono text-[11px] text-ink-muted">
                  {preset.base_url || t('modelSetupWizard.enterUrlManually')}
                </span>
                {preset.note ? (
                  <span className="mt-1 block text-[11px] text-ink-muted">{preset.note}</span>
                ) : null}
              </button>
            ))}
            {presets.length === 0 ? (
              <button type="button" onClick={() => setStep('credentials')}
                className="rounded-panel border border-line-strong bg-surface p-3 text-left">
                <span className="block text-body text-ink">{t('modelSetupWizard.enterOpenaiCompatibleUrl')}</span>
              </button>
            ) : null}
          </div>
          <div className="flex flex-wrap gap-2 border-t border-line pt-3">
            <button type="button" onClick={onSkip}
              className="rounded-control border border-line-strong px-3 py-1.5 text-caption">
              {t('modelSetupWizard.laterUseLocalFeatures')}
            </button>
          </div>
        </div>
      ) : null}

      {step === 'credentials' ? (
        <form onSubmit={save} className="space-y-3">
          <div className="flex flex-wrap items-center gap-2">
            <StatusBadge variant="info">
              {presets.find((item) => item.id === provider)?.label ?? t('modelSetupWizard.customService')}
            </StatusBadge>
            <button type="button" onClick={() => setStep('provider')}
              className="text-caption text-ink-secondary underline">
              {t('modelSetupWizard.chooseAgain')}
            </button>
          </div>
          <div className="space-y-1">
            <label htmlFor="wizard-base-url" className="block text-caption">{t('modelSetupWizard.modelServiceUrlBase')}</label>
            <input id="wizard-base-url" type="url" required maxLength={512} className={INPUT} value={baseUrl}
              onChange={(event) => setBaseUrl(event.target.value)}
              placeholder="https://api.example.com/v1" disabled={busy} />
          </div>
          <div className="space-y-1">
            <label htmlFor="wizard-model" className="block text-caption">{t('llmStatusCard.modelName')}</label>
            <input id="wizard-model" required maxLength={128} className={INPUT} value={model} list="wizard-model-options"
              onChange={(event) => setModel(event.target.value)} disabled={busy} />
            <datalist id="wizard-model-options">
              {(presets.find((item) => item.id === provider)?.models ?? []).map((name) => (
                <option key={name} value={name} />
              ))}
            </datalist>
          </div>
          <div className="space-y-1">
            <label htmlFor="wizard-api-key" className="block text-caption">API Key</label>
            <input id="wizard-api-key" type="password" required autoComplete="new-password" className={INPUT} value={apiKey}
              onChange={(event) => setApiKey(event.target.value)} disabled={busy} />
            <span className="block text-[11px] text-ink-muted">
              {t('modelSetupWizard.keyEncryptedLocalCredentials')}
            </span>
          </div>
          <div className="flex flex-wrap gap-2">
            <button type="submit" disabled={busy}
              className="rounded-control bg-accent px-3 py-1.5 text-caption text-on-accent">
              {busy ? t('modelSetupWizard.savingTesting') : t('modelSetupWizard.saveTestConnection')}
            </button>
            <button type="button" onClick={onSkip} disabled={busy}
              className="rounded-control border border-line-strong px-3 py-1.5 text-caption">
              {t('modelSetupWizard.noKeyYetSkip')}
            </button>
          </div>
        </form>
      ) : null}

      {step === 'result' && result ? (
        <div className="space-y-3">
          {result.status === 'ok' ? (
            <StatusBadge variant="success">{t('modelSetupWizard.setupCompleteConnectionOk')}</StatusBadge>
          ) : (
            <StatusBadge variant="warning">{t('modelSetupWizard.savedButConnectionTest')}</StatusBadge>
          )}
          <p className="text-caption text-ink">{result.message}</p>
          {result.status === 'budget_unavailable' ? (
            <p className="text-caption text-ink-muted">
              {t('modelSetupWizard.modelHasNoPricing')}
            </p>
          ) : null}
          {result.status !== 'ok' ? (
            <p className="text-caption text-ink-muted">
              {t('modelSetupWizard.commonCausesInvalidKey')}
            </p>
          ) : null}
          <div className="flex flex-wrap gap-2">
            <button type="button" onClick={onDone}
              className="rounded-control bg-accent px-3 py-1.5 text-caption text-on-accent">
              {t('modelSetupWizard.getStarted')}
            </button>
            {result.status !== 'ok' ? (
              <button type="button" onClick={() => setStep('credentials')}
                className="rounded-control border border-line-strong px-3 py-1.5 text-caption">
                {t('modelSetupWizard.editConfiguration')}
              </button>
            ) : null}
          </div>
        </div>
      ) : null}

      {error ? <p role="alert" className="mt-3 text-caption text-danger">{error}</p> : null}
    </Card>
  );
}
