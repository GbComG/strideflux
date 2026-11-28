import { useState } from 'react';
import { ApiError } from '../../api/client';
import { getModelProfiles } from '../../api/modelProfiles';
import {
  clearModelRoute, getEffectiveModel, getModelRoutes, getRoutingCatalog, putModelRoute,
} from '../../api/modelRouting';
import type { RouteKey, RoutingTask } from '../../api/modelRouting';
import Card from '../../components/Card';
import { useApi } from '../../hooks/useApi';
import { useI18n, translate } from '../../i18n';

const input = 'rounded-control border border-line bg-surface px-3 py-2 text-caption text-ink';
function levelLabels(): Record<string, string> {
  return { system: translate('modelRoutingCard.globalDefault'), agent: translate('modelRoutingCard.agentDefault'), task: translate('modelRoutingCard.taskOverride') };
}
function capabilityLabels(): Record<string, string> {
  return {
    tool_calling: translate('modelRoutingCard.toolCalling'), structured_output: translate('modelRoutingCard.structuredOutput'), streaming: translate('modelRoutingCard.streaming'),
    context_window: translate('modelRoutingCard.contextTokens'), max_output: translate('modelRoutingCard.outputTokens'),
  };
}

function Effective({ agent, task, revision }: { agent: string; task: RoutingTask; revision: number }) {
  const { t } = useI18n();
  const state = useApi(() => getEffectiveModel(agent, task.key), [agent, task.key, revision]);
  const item = state.data;
  if (state.error) return <p role="alert" className="text-caption">{state.error.message}</p>;
  if (!item) return <p className="text-caption text-ink-muted">{t('modelRoutingCard.loadingCurrentModel')}</p>;
  return (
    <div className="space-y-1 text-caption text-ink-muted">
      {item.model && <p>{t('modelRoutingCard.currentlyEffect', { v1: item.name ? `${item.name} · ` : '', model: item.model, v3: item.scope ? ` · ${levelLabels()[item.scope]}` : '' })}</p>}
      {item.message && <p role="alert">{item.message}</p>}
      {item.price_message && <p role="alert">{item.price_message}</p>}
      {task.required_capabilities.length > 0 && (
        <p>{t('modelRoutingCard.requiredTask', { v1: task.required_capabilities.map((key) => capabilityLabels()[key] ?? key).join(t('listSeparator.enumeration')) })}</p>
      )}
      {Object.keys(item.capabilities).length > 0 && (
        <p>{Object.entries(item.capabilities).map(([key, value]) =>
          `${capabilityLabels()[key] ?? key} ${value === null ? t('common.unknown') : typeof value === 'boolean' ? value ? t('modelRoutingCard.supported') : t('modelRoutingCard.notSupported') : value}`
        ).join(' · ')}</p>
      )}
    </div>
  );
}

export default function ModelRoutingCard({ libraryRevision, onChange }: { libraryRevision: number; onChange: () => void }) {
  const { t } = useI18n();
  const [revision, setRevision] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const catalog = useApi(getRoutingCatalog, []);
  const library = useApi(getModelProfiles, [libraryRevision, revision]);
  const assignments = useApi(getModelRoutes, [libraryRevision, revision]);

  async function assign(key: RouteKey, id: string) {
    setBusy(true);
    setError('');
    try {
      if (id) await putModelRoute({ ...key, profile_id: Number(id) });
      else await clearModelRoute(key);
      setRevision((value) => value + 1);
      onChange();
    } catch (cause) {
      setError(ApiError.from(cause).message);
    } finally {
      setBusy(false);
    }
  }

  function picker(label: string, key: RouteKey) {
    const selected = assignments.data?.find((route) =>
      route.scope === key.scope && route.agent_key === key.agent_key && route.task_key === key.task_key);
    return (
      <label className="flex flex-wrap items-center gap-2 text-caption">
        {label}
        <select className={input} value={selected?.profile_id ?? ''} disabled={busy || !library.data || !assignments.data}
          onChange={(event) => void assign(key, event.target.value)}>
          <option value="">{key.scope === 'system' ? t('trainingLoadCard.notSet') : t('modelRoutingCard.inheritParent')}</option>
          {library.data?.profiles.map((profile) => (
            <option key={profile.id} value={profile.id} disabled={!profile.enabled}>
              {profile.name}{profile.enabled ? '' : t('modelRoutingCard.disabled')}
            </option>
          ))}
        </select>
      </label>
    );
  }

  return (
    <Card title={t('modelRoutingCard.modelAssignment')}>
      {(error || catalog.error || library.error || assignments.error) && (
        <p role="alert">{error || catalog.error?.message || library.error?.message || assignments.error?.message}</p>
      )}
      <div className="space-y-3">
        {picker(t('modelRoutingCard.globalDefault'), { scope: 'system', agent_key: '', task_key: '' })}
        {catalog.data?.agents.map((agent) => (
          <section key={agent.key} className="space-y-2 rounded-control border border-line p-3">
            <h3 className="font-medium">{agent.key === 'runnerdata' ? t('app.brandName') : agent.name}</h3>
            {picker(t('modelRoutingCard.default', { name: agent.key === 'runnerdata' ? t('app.brandName') : agent.name }), { scope: 'agent', agent_key: agent.key, task_key: '' })}
            {agent.tasks.map((task) => (
              <div key={task.key} className="space-y-1 border-t border-line pt-2">
                {picker(task.name, { scope: 'task', agent_key: agent.key, task_key: task.key })}
                <Effective agent={agent.key} task={task} revision={libraryRevision + revision} />
              </div>
            ))}
          </section>
        ))}
      </div>
    </Card>
  );
}
