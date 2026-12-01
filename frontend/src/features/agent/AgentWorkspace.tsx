/** Agent 工作台：三栏（会话 / 执行 / 上下文），全部接真实接口。 */
import { useCallback, useEffect, useState } from 'react';
import { useI18n } from '../../i18n';
import AgentRunPanel from './AgentRunPanel';
import SessionSidebar from './SessionSidebar';
import ContextPanel from './ContextPanel';
import PermissionBar from './PermissionBar';

export default function AgentWorkspace() {
  const { t } = useI18n();
  const [conversationId, setConversationId] = useState<number | null>(null);
  const [leftOpen, setLeftOpen] = useState(true);
  const [rightOpen, setRightOpen] = useState(true);
  const [task, setTask] = useState<{ runId: string | null; step: number | null; status: string }>({
    runId: null, step: null, status: 'idle',
  });

  useEffect(() => {
    if (conversationId === null) return;
    setTask({ runId: null, step: null, status: 'idle' });
  }, [conversationId]);

  const onTaskChange = useCallback((next: { runId: string | null; step: number | null; status: string }) => {
    setTask(next);
  }, []);

  return (
    <div className="flex min-h-[36rem] gap-3">
      <aside
        className={`${leftOpen ? 'w-[15rem]' : 'w-10'} shrink-0 transition-[width] duration-200`}
        aria-label={t('agentWorkspace.sessions')}
      >
        <SessionSidebar
          collapsed={!leftOpen}
          onToggle={() => setLeftOpen((value) => !value)}
          selected={conversationId}
          onSelect={setConversationId}
        />
      </aside>

      <section className="min-w-0 flex-1">
        <div className="rounded-panel border border-line bg-surface p-4">
          <div className="mb-2">
            <PermissionBar />
          </div>
          <div className="mb-3 flex items-center justify-between">
            <h2 className="text-subtitle font-medium text-ink">{t('agentWorkspace.execution')}</h2>
            <span className="text-caption text-ink-tertiary">
              {conversationId ? t('agentWorkspace.boundTo', { id: String(conversationId) }) : t('agentWorkspace.noSession')}
            </span>
          </div>
          <AgentRunPanel conversationId={conversationId} onTaskChange={onTaskChange} />
        </div>
      </section>

      <aside
        className={`${rightOpen ? 'w-[18rem]' : 'w-10'} shrink-0 transition-[width] duration-200`}
        aria-label={t('agentWorkspace.context')}
      >
        <ContextPanel
          collapsed={!rightOpen}
          onToggle={() => setRightOpen((value) => !value)}
          conversationId={conversationId}
          task={task}
        />
      </aside>
    </div>
  );
}
