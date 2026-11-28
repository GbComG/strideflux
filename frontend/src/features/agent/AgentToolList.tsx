import Card from '../../components/Card';
import EmptyState from '../../components/EmptyState';
import Skeleton from '../../components/Skeleton';
import StatusBadge from '../../components/StatusBadge';
import { useApi } from '../../hooks/useApi';
import { listAgentTools, type AgentTool } from '../../api/agent';
import { useI18n } from '../../i18n';

/**
 * 已注册工具只读清单（GET /agent/tools）。
 * 只展示后端 ToolRegistry 当前暴露的工具与权限范围；不发起调用、不渲染示例问答。
 */
function ToolItem({ tool }: { tool: AgentTool }) {
  const { t } = useI18n();
  const paramCount = tool.parameters.properties ? Object.keys(tool.parameters.properties).length : 0;

  return (
    <li className="rounded-control border border-line bg-surface-sunken p-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono text-[12px] text-ink">{tool.name}</span>
        <StatusBadge variant="info">{tool.permission_scope}</StatusBadge>
      </div>
      <p className="mt-1.5 text-[12px] leading-relaxed text-ink-secondary">{tool.description}</p>
      <p className="mt-2 text-[11px] text-ink-muted">
        {t('agentToolList.timeoutSMaxItems', { v1: Math.round(tool.timeout_s), max_items: tool.max_items, paramCount })}
      </p>
    </li>
  );
}

export default function AgentToolList() {
  const { t } = useI18n();
  const { data, error, loading, reload } = useApi(() => listAgentTools(), []);

  return (
    <Card
      title={t('agentToolList.registeredTools')}
      description={t('agentToolList.toolsOnlyReadYour')}
      padding="sm"
    >
      {loading ? (
        <Skeleton lines={4} />
      ) : error ? (
        <div className="rounded-panel border border-danger/30 bg-danger-soft p-4">
          <p className="text-body font-medium text-danger">{t('agentToolList.failedLoadToolList')}</p>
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
      ) : !data || data.items.length === 0 ? (
        <EmptyState
          title={t('agentToolList.noRegisteredTools')}
          description={t('agentToolList.backendToolregistryCurrentlyExposes')}
          hint="GET /api/v1/agent/tools"
          compact
        />
      ) : (
        <ul className="space-y-3">
          {data.items.map((tool) => (
            <ToolItem key={tool.name} tool={tool} />
          ))}
        </ul>
      )}
    </Card>
  );
}
