import { useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import PageHeader from '../components/PageHeader';
import Card from '../components/Card';
import StatusBadge from '../components/StatusBadge';
import AgentChat from '../features/agent/AgentChat';
import AgentToolList from '../features/agent/AgentToolList';
import ConversationList from '../features/agent/ConversationList';
import PersistentAgentChat from '../features/agent/PersistentAgentChat';
import TrainingMemoryCard from '../features/agent/TrainingMemoryCard';
import { useI18n } from '../i18n';

export default function AgentPage() {
  const { t } = useI18n();
  const [params, setParams] = useSearchParams();
  const [singleTurn, setSingleTurn] = useState(false);
  const [memoryOpen, setMemoryOpen] = useState(false);
  const raw = params.get('conversation');
  const candidate = Number(raw);
  const conversation = raw && /^[1-9][0-9]*$/.test(raw) && Number.isSafeInteger(candidate) ? candidate : null;

  function selectConversation(id: number) {
    setSingleTurn(false);
    setParams((previous) => {
      const next = new URLSearchParams(previous);
      next.set('conversation', String(id));
      return next;
    });
  }

  return (
    <div>
      <PageHeader
        title={t('agentPage.aiTrainingAssistant')}
        description={t('agentPage.askAboutYourOwn')}
      />

      <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-[220px_minmax(0,1fr)_260px]">
        <ConversationList selected={singleTurn ? null : conversation} onSelect={selectConversation} />

        <Card
          title={singleTurn ? t('agentPage.singleTurnQ') : t('agentPage.conversation')}
          actions={(
            <button type="button"
              className="rounded-control border border-line px-2 py-1 text-caption text-ink-secondary hover:text-ink"
              onClick={() => setSingleTurn((value) => !value)}>
              {singleTurn ? t('agentPage.backSavedConversations') : t('agentPage.singleTurnQ')}
            </button>
          )}
          padding="md"
        >
          {singleTurn ? <AgentChat /> : conversation !== null
            ? <PersistentAgentChat key={conversation} conversationId={conversation} />
            : (
              <div className="flex min-h-[15rem] flex-col justify-center rounded-card border border-dashed border-line bg-surface-sunken p-5">
                <p className="text-subtitle font-medium text-ink">{t('agentPage.startConversation')}</p>
                <p className="mt-1 text-caption text-ink-secondary">{t('agentPage.createConversationOrPick')}</p>
                <div className="mt-3"><StatusBadge variant="neutral">{t('agentPage.readOnlyQueries')}</StatusBadge></div>
              </div>
            )}
        </Card>

        <div className="space-y-3">
          <Link to="/training-plans" className="block text-caption text-accent hover:text-accent-strong">
            {t('trainingPlans.title')}
          </Link>
          <button type="button" aria-expanded={memoryOpen} className="text-caption text-accent"
            onClick={() => setMemoryOpen((open) => !open)}>{t('agentPage.manageTrainingMemory')}</button>
          {memoryOpen && <TrainingMemoryCard />}
          <details className="rounded-panel border border-line bg-surface p-3 text-caption">
            <summary className="cursor-pointer font-medium">{t('agentToolList.registeredTools')}</summary>
            <div className="mt-3"><AgentToolList /></div>
          </details>
        </div>
      </div>
    </div>
  );
}
