import { useState } from 'react';
import type { FormEvent } from 'react';
import Card from '../../components/Card';
import { ApiError } from '../../api/client';
import {
  deleteModelProfile, getModelProfiles, saveModelProfile, selectDefaultProfile,
  setModelProfileEnabled, testModelProfile,
} from '../../api/modelProfiles';
import type { ModelProfile } from '../../api/modelProfiles';
import { getLlmPresets, getSettings } from '../../api/settings';
import { useApi } from '../../hooks/useApi';
import { useI18n } from '../../i18n';

const control = 'rounded-control border border-line px-3 py-1.5 text-caption text-ink disabled:opacity-50';
const inputClass = 'block w-full rounded-control border border-line bg-surface px-3 py-2 text-ink';
const emptyForm = { name: '', provider_key: 'custom', base_url: '', model: '', api_key: '' };

export default function ModelLibraryCard({ libraryRevision, onChange }: { libraryRevision: number; onChange?: () => void }) {
  const { t } = useI18n();
  const [revision, reload] = useState(0);
  const [editing, setEditing] = useState<ModelProfile | null | undefined>();
  const [form, setForm] = useState(emptyForm);
  const [deleting, confirmDelete] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState('');
  const library = useApi(getModelProfiles, [revision, libraryRevision]);
  const presets = useApi(getLlmPresets, []);
  const settings = useApi(getSettings, []);

  async function act(operation: () => Promise<unknown>) {
    setBusy(true);
    setError('');
    setResult('');
    try {
      await operation();
      reload((value) => value + 1);
      onChange?.();
    } catch (cause) {
      setError(ApiError.from(cause).message);
    } finally {
      setBusy(false);
    }
  }

  function start(profile: ModelProfile | null) {
    setEditing(profile);
    setForm(profile ? {
      name: profile.name,
      provider_key: profile.provider_key,
      base_url: profile.base_url ?? '',
      model: profile.model ?? '',
      api_key: '',
    } : emptyForm);
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void act(async () => {
      const payload = { ...form, api_key: form.api_key || undefined };
      await saveModelProfile(payload, editing?.id);
      setForm(emptyForm);
      setEditing(undefined);
    });
  }

  return (
    <Card title={t('modelLibraryCard.modelConfigurations')} description={t('modelLibraryCard.supportsOpenaiChatCompletions')}>
      {settings.data?.llm.root_key_configured === false && (
        <p role="status" className="text-caption text-ink-muted">{t('modelLibraryCard.localCredentialProtectionNot')}</p>
      )}
      {library.loading && <p role="status">{t('modelLibraryCard.loadingModelConfigurations')}</p>}
      {library.error && <p role="alert">{library.error.message}</p>}
      {error && <p role="alert" className="mb-2 text-caption">{error}</p>}
      {result && <p role="status" className="mb-2 text-caption">{result}</p>}
      <ul className="space-y-3">
        {library.data?.profiles.map((profile) => (
          <li key={profile.id} className="rounded-control border border-line p-3">
            <p className="break-all font-medium text-ink">{profile.name}{profile.id === library.data?.default_profile_id ? t('modelLibraryCard.globalDefault') : ''}</p>
            <p className="break-all text-caption text-ink-muted">
              {profile.provider_key} · {profile.model || t('modelLibraryCard.incomplete')} · {profile.enabled ? t('modelLibraryCard.enabled') : t('sourceStatus.status.disabled')} · {profile.connection_status ?? t('modelLibraryCard.notTested')}
            </p>
            <p className="break-all text-caption text-ink-muted">{profile.base_url || t('modelLibraryCard.noAddressSet')} · API Key {profile.api_key_masked || t('sourceStatus.status.unconfigured')}</p>
            <div className="mt-2 flex flex-wrap gap-2">
              <button type="button" className={control} disabled={busy} onClick={() => start(profile)}>{t('common.edit')}</button>
              <button type="button" className={control} disabled={busy || !profile.enabled}
                onClick={() => void act(async () => {
                  const tested = await testModelProfile(profile.id);
                  setResult(`${profile.name} · ${tested.message}`);
                })}>{t('llmStatusCard.testConnection')}</button>
              <button type="button" className={control} disabled={busy}
                onClick={() => void act(() => setModelProfileEnabled(profile.id, !profile.enabled))}>
                {profile.enabled ? t('modelLibraryCard.disable') : t('modelLibraryCard.enable')}
              </button>
              <button type="button" className={control}
                disabled={busy || !profile.enabled || profile.id === library.data?.default_profile_id}
                onClick={() => void act(() => selectDefaultProfile(profile.id))}>{t('modelLibraryCard.setAsGlobalDefault')}</button>
              <button type="button" className={control} disabled={busy}
                onClick={() => confirmDelete(profile.id)}>{t('common.delete')}</button>
            </div>
            {deleting === profile.id && (
              <div role="alertdialog" aria-label={t('modelLibraryCard.delete', { name: profile.name })} className="mt-2 flex flex-wrap items-center gap-2">
                <p>{t('modelLibraryCard.deleteConfigurationCredentials', { name: profile.name })}</p>
                <button type="button" className={control} disabled={busy}
                  onClick={() => void act(async () => {
                    await deleteModelProfile(profile.id);
                    confirmDelete(null);
                    if (editing?.id === profile.id) setEditing(undefined);
                  })}>{t('llmStatusCard.confirmDelete')}</button>
                <button type="button" className={control} disabled={busy} onClick={() => confirmDelete(null)}>{t('common.cancel')}</button>
              </div>
            )}
          </li>
        ))}
      </ul>
      {editing === undefined ? (
        <button type="button" className={`mt-3 ${control}`} disabled={busy} onClick={() => start(null)}>{t('modelLibraryCard.addModel')}</button>
      ) : (
        <form className="mt-4 space-y-3" onSubmit={submit}>
          <h3 className="font-medium">{editing ? t('modelLibraryCard.editModel') : t('modelLibraryCard.addModel')}</h3>
          <label className="block text-caption">{t('modelLibraryCard.configurationName')}
            <input className={inputClass} required maxLength={64} value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })} />
          </label>
          <label className="block text-caption">{t('modelLibraryCard.provider')}
            <select className={inputClass} value={form.provider_key}
              onChange={(e) => {
                const preset = presets.data?.presets.find((item) => item.id === e.target.value);
                setForm({
                  ...form, provider_key: e.target.value,
                  base_url: preset?.base_url || form.base_url,
                  model: preset?.models[0] || form.model, api_key: '',
                });
              }}>
              <option value="custom">{t('modelLibraryCard.custom')}</option>
              {form.provider_key !== 'custom' && !presets.data?.presets.some((preset) => preset.id === form.provider_key) &&
                <option value={form.provider_key}>{form.provider_key}</option>}
              {presets.data?.presets.filter((preset) => preset.id !== 'custom').map((preset) =>
                <option key={preset.id} value={preset.id}>{preset.label}</option>)}
            </select>
          </label>
          <label className="block text-caption">Base URL
            <input className={inputClass} type="url" required maxLength={512} value={form.base_url}
              onChange={(e) => setForm({ ...form, base_url: e.target.value })} />
          </label>
          <label className="block text-caption">Model ID
            <input className={inputClass} required maxLength={128} value={form.model}
              onChange={(e) => setForm({ ...form, model: e.target.value })} />
          </label>
          <label className="block text-caption">API Key
            <input className={inputClass} type="password" autoComplete="new-password" maxLength={480}
              placeholder={editing?.api_key_configured ? t('modelLibraryCard.leaveBlankKeepCurrent') : ''}
              value={form.api_key} onChange={(e) => setForm({ ...form, api_key: e.target.value })} />
          </label>
          <div className="flex gap-2">
            <button className={control} type="submit" disabled={busy}>{t('common.save')}</button>
            <button className={control} type="button" disabled={busy}
              onClick={() => { setForm(emptyForm); setEditing(undefined); }}>{t('common.cancel')}</button>
          </div>
        </form>
      )}
      <p className="mt-3 text-caption text-ink-muted">{t('modelLibraryCard.connectionTestsGoThrough')}</p>
    </Card>
  );
}
