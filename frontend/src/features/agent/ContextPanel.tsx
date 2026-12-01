/** 右栏：训练上下文（任务 / 工具 / MCP / 计划 / 记忆 / 预算），全部接真实接口。 */
import { useCallback, useEffect, useState } from 'react';
import { ApiError } from '../../api/client';
import { getAgentBudget, listAgentTools, type AgentTool, type AgentBudget } from '../../api/agent';
import { listSources, type SourceList } from '../../api/sources';
import { getTrainingAssets, getTrainingPlan, type PlanVersionContent } from '../../api/trainingAssets';
import { useI18n } from '../../i18n';
import StatusBadge from '../../components/StatusBadge';
import TrainingMemoryCard from './TrainingMemoryCard';
import PlanMonthView from './PlanMonthView';

type Tab = 'task' | 'tools' | 'mcp' | 'plan' | 'memory' | 'budget';

interface Props {
  collapsed: boolean;
  onToggle: () => void;
  conversationId: number | null;
  task: { runId: string | null; step: number | null; status: string };
}

const TABS: Tab[] = ['task', 'tools', 'mcp', 'plan', 'memory', 'budget'];

export default function ContextPanel({ collapsed, onToggle, conversationId, task }: Props) {
  const { t } = useI18n();
  const [tab, setTab] = useState<Tab>('task');
  const [tools, setTools] = useState<AgentTool[]>([]);
  const [sources, setSources] = useState<SourceList | null>(null);
  const [plan, setPlan] = useState<PlanVersionContent | null>(null);
  const [budget, setBudget] = useState<AgentBudget | null>(null);
  const [error, setError] = useState<ApiError | null>(null);

  const loadTab = useCallback(async (target: Tab, signal: AbortSignal) => {
    try {
      if (target === 'tools') setTools((await listAgentTools({ signal })).items);
      if (target === 'mcp') setSources(await listSources({ signal }));
      if (target === 'plan') {
        const snapshot = await getTrainingAssets({ signal });
        if (snapshot.plans[0]) setPlan(await getTrainingPlan(snapshot.plans[0].plan_id, undefined, { signal }));
      }
      if (target === 'budget') setBudget(await getAgentBudget({ signal }));
      setError(null);
    } catch (cause) {
      if (!signal.aborted) setError(ApiError.from(cause));
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void loadTab(tab, controller.signal);
    return () => controller.abort();
  }, [loadTab, tab]);

  if (collapsed) {
    return (
      <button type="button" aria-label={t('agentWorkspace.expandContext')}
        className="h-full w-10 rounded-panel border border-line bg-surface text-caption"
        onClick={onToggle}>‹</button>
    );
  }

  return (
    <div className="flex h-full flex-col rounded-panel border border-line bg-surface p-3">
      <div className="flex items-center justify-between">
        <h2 className="text-caption font-medium text-ink">{t('agentWorkspace.context')}</h2>
        <button type="button" aria-label={t('agentWorkspace.collapse')}
          className="text-caption text-ink-tertiary" onClick={onToggle}>›</button>
      </div>

      <div className="mt-2 flex flex-wrap gap-1">
        {TABS.map((item) => (
          <button key={item} type="button"
            className={`rounded-control px-2 py-0.5 text-[11px] ${tab === item ? 'bg-accent text-on-accent' : 'border border-line text-ink-secondary'}`}
            onClick={() => setTab(item)}>
            {t(`agentWorkspace.tab_${item}`)}
          </button>
        ))}
      </div>

      {error && <p role="alert" className="mt-2 text-[11px] text-danger">{error.code}: {error.message}</p>}

      <div className="mt-2 min-h-0 flex-1 overflow-auto text-caption text-ink-secondary">
        {tab === 'task' && (
          <dl className="space-y-1">
            <div className="flex justify-between"><dt>{t('agentWorkspace.taskSession')}</dt><dd>{conversationId ?? '—'}</dd></div>
            <div className="flex justify-between"><dt>{t('agentWorkspace.taskRun')}</dt><dd className="truncate">{task.runId ?? '—'}</dd></div>
            <div className="flex justify-between"><dt>{t('agentWorkspace.taskStep')}</dt><dd>{task.step ?? '—'}</dd></div>
            <div className="flex justify-between"><dt>{t('agentWorkspace.taskStatus')}</dt><dd>{task.status}</dd></div>
          </dl>
        )}

        {tab === 'tools' && (
          <ul className="space-y-1">
            {tools.map((tool) => (
              <li key={tool.name}>
                <details>
                  <summary className="cursor-pointer truncate font-mono text-[11px]">{tool.name}</summary>
                  <p className="mt-1 text-[11px] text-ink-tertiary">{tool.description}</p>
                </details>
              </li>
            ))}
            {tools.length === 0 && <li className="text-[11px] text-ink-tertiary">{t('agentWorkspace.loading')}</li>}
          </ul>
        )}

        {tab === 'mcp' && (
          <ul className="space-y-1">
            {(sources?.items ?? []).map((source) => (
              <li key={source.id} className="flex items-center justify-between gap-2">
                <span className="truncate">{source.name}</span>
                <StatusBadge variant={source.status === 'connected' ? 'success' : 'neutral'}>{source.status}</StatusBadge>
              </li>
            ))}
            {(sources?.items ?? []).length === 0 && <li className="text-[11px] text-ink-tertiary">{t('agentWorkspace.noSources')}</li>}
          </ul>
        )}

        {tab === 'plan' && (
          <div className="space-y-2">
            {!plan && <p className="text-[11px] text-ink-tertiary">{t('agentWorkspace.noPlan')}</p>}
            {plan && (
              <>
                <div className="flex items-center justify-between">
                  <span className="font-medium text-ink">{plan.plan_id} · v{plan.version}</span>
                  <StatusBadge variant={plan.confirmed_by_user ? 'success' : 'warning'}>
                    {plan.confirmed_by_user ? t('agentWorkspace.effective') : t('agentWorkspace.draft')}
                  </StatusBadge>
                </div>
                <p className="text-[11px] text-ink-tertiary">{plan.reason}</p>
                <PlanMonthView plan={plan} />
              </>
            )}
          </div>
        )}

        {tab === 'memory' && <TrainingMemoryCard />}

        {tab === 'budget' && (
          <dl className="space-y-1">
            {budget ? (
              <>
                <div className="flex justify-between"><dt>{t('agentWorkspace.budgetToday')}</dt><dd>{budget.day_used} / {budget.day_limit} {budget.currency}</dd></div>
                <div className="flex justify-between"><dt>{t('agentWorkspace.budgetMonth')}</dt><dd>{budget.month_used} / {budget.month_limit} {budget.currency}</dd></div>
                <div className="flex justify-between"><dt>{t('agentWorkspace.budgetRequests')}</dt><dd>{budget.recent_requests}</dd></div>
              </>
            ) : <dd className="text-[11px] text-ink-tertiary">{t('agentWorkspace.loading')}</dd>}
          </dl>
        )}
      </div>
    </div>
  );
}
