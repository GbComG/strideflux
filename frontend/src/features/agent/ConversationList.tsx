import { useEffect, useRef, useState } from 'react';
import { createAgentConversation, listAgentConversations, type AgentConversation } from '../../api/agent';
import { ApiError } from '../../api/client';
import Card from '../../components/Card';
import { useI18n } from '../../i18n';

const DATE_FORMAT = new Intl.DateTimeFormat('zh-CN', { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });

interface ConversationListProps {
  selected: number | null;
  onSelect: (id: number) => void;
}

export default function ConversationList({ selected, onSelect }: ConversationListProps) {
  const { t } = useI18n();
  const [items, setItems] = useState<AgentConversation[]>([]);
  const [next, setNext] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [creating, setCreating] = useState(false);
  const [listError, setListError] = useState<ApiError | null>(null);
  const [createError, setCreateError] = useState<ApiError | null>(null);
  const [reload, setReload] = useState(0);
  const life = useRef<AbortController | null>(null);
  const createLock = useRef(false);

  useEffect(() => {
    const controller = new AbortController();
    life.current = controller;
    return () => controller.abort();
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setListError(null);
    void listAgentConversations({ signal: controller.signal })
      .then((page) => {
        if (controller.signal.aborted) return;
        setItems(page.items);
        setNext(page.next_cursor);
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) setListError(ApiError.from(error));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [reload]);

  async function create() {
    const signal = life.current?.signal;
    if (!signal || createLock.current) return;
    createLock.current = true;
    setCreating(true);
    setCreateError(null);
    try {
      const conversation = await createAgentConversation(signal);
      if (signal.aborted) return;
      setItems((previous) => [conversation, ...previous.filter(({ id }) => id !== conversation.id)]);
      onSelect(conversation.id);
      setReload((value) => value + 1);
    } catch (error) {
      if (!signal.aborted) setCreateError(ApiError.from(error));
    } finally {
      createLock.current = false;
      if (!signal.aborted) setCreating(false);
    }
  }

  async function loadMore() {
    const signal = life.current?.signal;
    if (!signal || !next || loading) return;
    setLoading(true);
    setListError(null);
    try {
      const page = await listAgentConversations({ cursor: next, signal });
      if (signal.aborted) return;
      setItems((previous) => {
        const ids = new Set(previous.map(({ id }) => id));
        return [...previous, ...page.items.filter(({ id }) => !ids.has(id))];
      });
      setNext(page.next_cursor);
    } catch (error) {
      if (!signal.aborted) setListError(ApiError.from(error));
    } finally {
      if (!signal.aborted) setLoading(false);
    }
  }

  return (
    <Card title={t('conversationList.conversations')} padding="sm">
      <button
        type="button"
        onClick={() => void create()}
        disabled={creating}
        className="w-full rounded-control bg-accent px-3 py-2 text-caption font-medium text-on-accent hover:opacity-90 disabled:opacity-50"
      >
        {creating ? t('conversationList.creating') : t('conversationList.newConversation')}
      </button>
      {createError && <p role="alert" className="mt-2 text-caption text-danger">{createError.message}</p>}
      {listError && (
        <p role="alert" className="mt-2 text-caption text-danger">
          {listError.message}{' '}
          <button type="button" className="underline" onClick={() => setReload((value) => value + 1)}>{t('conversationList.reloadConversations')}</button>
        </p>
      )}
      {loading && !items.length && <p role="status" className="mt-3 text-caption text-ink-muted">{t('conversationList.loadingConversations')}</p>}
      {!loading && !listError && !items.length && <p className="mt-3 text-caption text-ink-muted">{t('conversationList.noPastConversationsYet')}</p>}
      {items.length > 0 && (
        <nav aria-label={t('conversationList.pastConversations')} className="mt-3 max-h-[26rem] overflow-y-auto">
          <ul className="space-y-1">
            {items.map((item) => (
              <li key={item.id}>
                <button
                  type="button"
                  aria-current={selected === item.id ? 'true' : undefined}
                  onClick={() => onSelect(item.id)}
                  className={`w-full min-w-0 rounded-control border px-3 py-2 text-left ${selected === item.id
                    ? 'border-accent/35 bg-accent-soft text-ink'
                    : 'border-transparent text-ink-secondary hover:border-line hover:bg-surface-raised'}`}
                >
                  <span className="block truncate text-body">{item.title || t('conversationList.conversation', { id: item.id })}</span>
                  <time className="block text-caption text-ink-muted" dateTime={item.updated_at}>
                    {DATE_FORMAT.format(new Date(item.updated_at))}
                  </time>
                </button>
              </li>
            ))}
          </ul>
          {next && (
            <button type="button" disabled={loading} onClick={() => void loadMore()}
              className="mt-2 w-full rounded-control border border-line px-2 py-1.5 text-caption text-ink-secondary">
              {loading ? t('persistentAgentChat.loading') : t('conversationList.moreConversations')}
            </button>
          )}
        </nav>
      )}
    </Card>
  );
}
