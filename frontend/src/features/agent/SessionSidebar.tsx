/** 左栏：会话管理（新建 / 搜索 / 重命名 / 删除），全部走真实接口。 */
import { useCallback, useEffect, useState } from 'react';
import { ApiError } from '../../api/client';
import {
  type AgentConversation,
  createAgentConversation,
  deleteAgentConversation,
  listAgentConversations,
  renameAgentConversation,
} from '../../api/agent';
import { useI18n } from '../../i18n';

interface Props {
  collapsed: boolean;
  onToggle: () => void;
  selected: number | null;
  onSelect: (id: number | null) => void;
}

export default function SessionSidebar({ collapsed, onToggle, selected, onSelect }: Props) {
  const { t } = useI18n();
  const [items, setItems] = useState<AgentConversation[]>([]);
  const [query, setQuery] = useState('');
  const [error, setError] = useState<ApiError | null>(null);
  const [editing, setEditing] = useState<number | null>(null);
  const [draft, setDraft] = useState('');

  const load = useCallback(async (q: string, signal?: AbortSignal) => {
    try {
      const page = await listAgentConversations({ q: q || undefined, signal });
      setItems(page.items);
      setError(null);
    } catch (cause) {
      if (!signal?.aborted) setError(ApiError.from(cause));
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void load(query, controller.signal);
    return () => controller.abort();
  }, [load, query]);

  const create = useCallback(async () => {
    try {
      const created = await createAgentConversation();
      setItems((previous) => [created, ...previous]);
      onSelect(created.id);
      setError(null);
    } catch (cause) {
      setError(ApiError.from(cause));
    }
  }, [onSelect]);

  const rename = useCallback(async (id: number) => {
    const title = draft.trim();
    if (!title) { setEditing(null); return; }
    try {
      const updated = await renameAgentConversation(id, title);
      setItems((previous) => previous.map((item) => (item.id === id ? updated : item)));
      setEditing(null);
      setError(null);
    } catch (cause) {
      setError(ApiError.from(cause));
    }
  }, [draft]);

  const remove = useCallback(async (id: number) => {
    try {
      await deleteAgentConversation(id);
      setItems((previous) => previous.filter((item) => item.id !== id));
      if (selected === id) onSelect(null);
      setError(null);
    } catch (cause) {
      setError(ApiError.from(cause));
    }
  }, [onSelect, selected]);

  if (collapsed) {
    return (
      <button type="button" aria-label={t('agentWorkspace.expandSessions')}
        className="h-full w-10 rounded-panel border border-line bg-surface text-caption"
        onClick={onToggle}>›</button>
    );
  }

  return (
    <div className="flex h-full flex-col rounded-panel border border-line bg-surface p-3">
      <div className="flex items-center justify-between">
        <h2 className="text-caption font-medium text-ink">{t('agentWorkspace.sessions')}</h2>
        <button type="button" aria-label={t('agentWorkspace.collapse')}
          className="text-caption text-ink-tertiary" onClick={onToggle}>‹</button>
      </div>

      <button type="button" className="mt-2 rounded-control bg-accent px-2 py-1 text-caption text-on-accent"
        onClick={() => void create()}>{t('agentWorkspace.newSession')}</button>

      <input
        className="mt-2 w-full rounded-control border border-line bg-surface px-2 py-1 text-caption"
        placeholder={t('agentWorkspace.searchSessions')}
        aria-label={t('agentWorkspace.searchSessions')}
        value={query} onChange={(event) => setQuery(event.target.value)}
      />

      {error && <p role="alert" className="mt-2 text-[11px] text-danger">{error.code}</p>}

      <ul className="mt-2 flex-1 space-y-1 overflow-auto">
        {items.map((item) => (
          <li key={item.id} className={`rounded-card px-2 py-1 text-caption ${selected === item.id ? 'bg-surface-sunken' : ''}`}>
            {editing === item.id ? (
              <input
                autoFocus className="w-full rounded border border-line px-1 py-0.5 text-[12px]"
                value={draft} aria-label={t('agentWorkspace.renameHint')}
                onChange={(event) => setDraft(event.target.value)}
                onBlur={() => void rename(item.id)}
                onKeyDown={(event) => { if (event.key === 'Enter') void rename(item.id); }}
              />
            ) : (
              <button type="button" className="block w-full truncate text-left hover:text-accent"
                onClick={() => onSelect(item.id)}>
                {item.title || t('agentWorkspace.untitled', { id: String(item.id) })}
              </button>
            )}
            <div className="mt-0.5 flex gap-2 text-[11px] text-ink-tertiary">
              <button type="button" onClick={() => { setEditing(item.id); setDraft(item.title ?? ''); }}>
                {t('agentWorkspace.rename')}
              </button>
              <button type="button" className="text-danger" onClick={() => void remove(item.id)}>
                {t('agentWorkspace.delete')}
              </button>
            </div>
          </li>
        ))}
        {items.length === 0 && <li className="text-[11px] text-ink-tertiary">{t('agentWorkspace.emptySessions')}</li>}
      </ul>
    </div>
  );
}
