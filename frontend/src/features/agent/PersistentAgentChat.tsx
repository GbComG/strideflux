import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import {
  listAgentMessages,
  listAgentToolAudits,
  sendAgentTurn,
  watchAgentTurn,
  type AgentLiveTool,
  type AgentConversationMessage,
  type AgentMessageState,
  type AgentToolAudit,
  type AgentTurnRequest,
} from '../../api/agent';
import { ApiError } from '../../api/client';
import StatusBadge, { type BadgeVariant } from '../../components/StatusBadge';
import AgentAnswer from './AgentAnswer';
import PlanProposalCard from './PlanProposalCard';
import { VERIFICATION_LABEL } from './AgentChat';
import { useI18n, translate } from '../../i18n';

const POLL_MS = 1_500;
const MAX_LENGTH = 500;
function isUnconfirmed(error: ApiError) {
  return error.network || error.http_status === 503 || error.code === 'AGENT_OUTCOME_UNKNOWN';
}
function stateLabels(): Record<AgentMessageState, [string, BadgeVariant]> {
  return {
    legacy: [translate('persistentAgentChat.legacy'), 'neutral'],
    pending: [translate('persistentAgentChat.pending'), 'info'],
    running: [translate('persistentAgentChat.running'), 'info'],
    completed: [translate('persistentAgentChat.completed'), 'success'],
    failed: [translate('persistentAgentChat.failed'), 'danger'],
    unknown: [translate('persistentAgentChat.outcomeUnknown'), 'warning'],
  };
}
function toolStateLabels(): Record<AgentToolAudit['state'], string> {
  return {
    pending: translate('persistentAgentChat.pending'), running: translate('syncSummary.jobStatus.running'), ok: translate('syncSummary.jobStatus.succeeded'), error: translate('syncSummary.jobStatus.failed'),
    unknown: translate('persistentAgentChat.outcomeUnknown2'), denied: translate('persistentAgentChat.toolDenied'), rejected: translate('persistentAgentChat.notRun'), cancelled: translate('persistentAgentChat.cancelled'),
  };
}

function inflight(state: AgentMessageState) {
  return state === 'pending' || state === 'running';
}

function mergeMessages(previous: AgentConversationMessage[], incoming: AgentConversationMessage[]) {
  const byId = new Map(previous.map((message) => [message.id, message]));
  for (const message of incoming) {
    const last = byId.get(message.id);
    // A slower polling or POST response may still carry an earlier state.
    if (last && inflight(message.state)
      && (!inflight(last.state) || (last.state === 'running' && message.state === 'pending'))) continue;
    byId.set(message.id, message);
  }
  return [...byId.values()].sort((a, b) => a.id - b.id);
}

const attemptSlot = (id: number) => `runnerdata:agent:unconfirmed:${id}`;

function restoreAttempt(id: number): AgentTurnRequest | null {
  try {
    const value = JSON.parse(sessionStorage.getItem(attemptSlot(id)) ?? 'null') as Partial<AgentTurnRequest> | null;
    if (typeof value?.request_key !== 'string' || !/^[0-9a-f-]{36}$/i.test(value.request_key)
      || typeof value.content !== 'string' || !value.content.trim() || value.content.length > MAX_LENGTH) return null;
    return { request_key: value.request_key, content: value.content };
  } catch {
    return null;
  }
}

function saveAttempt(id: number, attempt: AgentTurnRequest) {
  try {
    sessionStorage.setItem(attemptSlot(id), JSON.stringify(attempt));
  } catch {
    // Restricted storage still allows retries in the mounted conversation.
  }
}

function forgetAttempt(id: number, requestKey: string) {
  try {
    if (restoreAttempt(id)?.request_key === requestKey) sessionStorage.removeItem(attemptSlot(id));
  } catch {
    // Storage is optional. The current tab still has the server's history.
  }
}

function UserBubble({ content }: { content: string }) {
  return (
    <div className="flex justify-end">
      <p className="max-w-[85%] whitespace-pre-wrap break-words rounded-card border border-accent/25 bg-accent-soft px-4 py-3 text-body text-ink">
        {content}
      </p>
    </div>
  );
}

function ToolAudit({ message }: { message: AgentConversationMessage }) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<AgentToolAudit[]>([]);
  const [next, setNext] = useState<number | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const [before, setBefore] = useState<number | undefined>();
  const [reload, setReload] = useState(0);
  const region = useId();
  const { conversation_id: conversationId, id, state } = message;

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    void listAgentToolAudits(conversationId, id, { beforeId: before, signal: controller.signal })
      .then((page) => {
        if (controller.signal.aborted) return;
        setItems((loaded) => before
          ? [...page.items, ...loaded.filter(({ id: auditId }) => !page.items.some(({ id: nextId }) => nextId === auditId))]
          : page.items);
        setNext(page.next_before_id);
      })
      .catch((cause: unknown) => {
        if (!controller.signal.aborted) setError(ApiError.from(cause));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [open, before, conversationId, id, state, reload]);

  return (
    <div className="mt-3 border-t border-line pt-2 text-caption">
      <button type="button" aria-expanded={open} aria-controls={region}
        className="font-medium text-ink-secondary underline-offset-4 hover:underline"
        onClick={() => { setBefore(undefined); setOpen(!open); }}>
        {t('modelRoutingCard.toolCalling')}
      </button>
      {open && (
        <div id={region} className="mt-2 space-y-1.5">
          {loading && <p role="status" className="text-ink-muted">{t('persistentAgentChat.loadingToolCalls')}</p>}
          {error && <p role="alert" className="text-danger">
            {error.message}{' '}
            <button type="button" className="underline" onClick={() => setReload((value) => value + 1)}>{t('common.retry')}</button>
          </p>}
          {!loading && !error && !items.length && <p className="text-ink-muted">{t('persistentAgentChat.noToolCallsTurn')}</p>}
          {items.map((audit) => (
            <div key={audit.id} className="flex flex-wrap items-center gap-x-2 gap-y-1 rounded-control bg-surface-sunken px-2 py-1.5 text-ink-secondary">
              <span className="break-all font-medium">{audit.tool_name}</span>
              <span>{toolStateLabels()[audit.state]}</span>
              {audit.duration_ms !== null && <span>{audit.duration_ms}ms</span>}
              {audit.summary && <span>{t('persistentAgentChat.items', { items_shown: audit.summary.items_shown, v2: audit.summary.truncated ? t('persistentAgentChat.truncated') : '' })}</span>}
              {audit.error_code && <span className="break-all text-warning">{audit.error_code}</span>}
            </div>
          ))}
          {next !== null && <button type="button" disabled={loading} className="underline" onClick={() => setBefore(next)}>{t('persistentAgentChat.earlierToolCalls')}</button>}
        </div>
      )}
    </div>
  );
}

export default function PersistentAgentChat({ conversationId }: { conversationId: number }) {
  const { t } = useI18n();
  const inputId = useId();
  const [messages, setMessages] = useState<AgentConversationMessage[]>([]);
  const [older, setOlder] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [historyError, setHistoryError] = useState<ApiError | null>(null);
  const [historyAuthorized, setHistoryAuthorized] = useState(false);
  const [liveTools, setLiveTools] = useState<{ messageId: number; items: AgentLiveTool[] } | null>(null);
  const [pollError, setPollError] = useState<ApiError | null>(null);
  const [sendError, setSendError] = useState<{ key: string; error: ApiError } | null>(null);
  const [reload, setReload] = useState(0);
  const [input, setInput] = useState('');
  const [attempt, setAttempt] = useState(() => restoreAttempt(conversationId));
  const inDoubt = useRef(attempt);
  const [sending, setSending] = useState(false);
  const life = useRef<AbortController | null>(null);
  const locked = useRef(false);
  const list = useRef<HTMLDivElement>(null);
  const followBottom = useRef(true);
  const previousOffset = useRef<number | null>(null);

  const clearAttempt = useCallback((key: string) => {
    if (inDoubt.current?.request_key !== key) return;
    inDoubt.current = null;
    forgetAttempt(conversationId, key);
    setAttempt(null);
    setSendError((current) => current?.key === key && isUnconfirmed(current.error) ? null : current);
  }, [conversationId]);

  const merge = useCallback((items: AgentConversationMessage[]) => {
    if (!items.length) return;
    setMessages((previous) => mergeMessages(previous, items));
    for (const item of items) {
      if (item.role === 'assistant' && item.request_key) clearAttempt(item.request_key);
    }
  }, [clearAttempt]);

  useEffect(() => {
    const controller = new AbortController();
    life.current = controller;
    return () => controller.abort();
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setHistoryError(null);
    void listAgentMessages(conversationId, { signal: controller.signal })
      .then((page) => {
        if (controller.signal.aborted) return;
        setHistoryAuthorized(true);
        merge(page.items);
        setOlder(page.next_before_id);
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) {
          setHistoryAuthorized(false);
          setHistoryError(ApiError.from(error));
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [conversationId, merge, reload]);

  const serverBusy = messages.some((message) => message.role === 'assistant' && inflight(message.state));
  const busyKey = messages.find((message) => message.role === 'assistant' && inflight(message.state))?.request_key;
  const watchKey = busyKey ?? attempt?.request_key;
  useEffect(() => {
    if (loading || !historyAuthorized || (!watchKey && !serverBusy)) return;
    const controller = new AbortController();
    let timer: number;
    async function observe() {
      if (controller.signal.aborted) return;
      let terminal = false;
      try {
        if (watchKey) {
          await watchAgentTurn(conversationId, watchKey, (snapshot) => {
            if (controller.signal.aborted) return;
            const { assistant, user, tools } = snapshot;
            merge(user ? [user, assistant] : [assistant]);
            setLiveTools({ messageId: assistant.id, items: tools });
            setPollError(null);
            terminal = !inflight(assistant.state);
          }, controller.signal);
        }
        if (terminal || controller.signal.aborted) return;
      } catch {
        // Before the server admits a POST the SSE lookup can return 404. The history GET
        // also supports older backends and proxies that do not pass event streams.
        if (controller.signal.aborted) return;
      }
      timer = window.setTimeout(pollHistory, POLL_MS);
    }
    async function pollHistory() {
      try {
        const page = await listAgentMessages(conversationId, { requestKey: watchKey, signal: controller.signal });
        if (controller.signal.aborted) return;
        merge(page.items);
        setPollError(null);
      } catch (error) {
        if (!controller.signal.aborted) setPollError(ApiError.from(error));
      }
      if (!controller.signal.aborted) void observe();
    }
    void observe();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [conversationId, historyAuthorized, loading, merge, watchKey]);

  useLayoutEffect(() => {
    const element = list.current;
    if (!element) return;
    if (previousOffset.current !== null) {
      element.scrollTop = element.scrollHeight - previousOffset.current;
      previousOffset.current = null;
    } else if (followBottom.current) {
      element.scrollTop = element.scrollHeight;
    }
  }, [messages, attempt, sending]);

  async function loadOlder() {
    const signal = life.current?.signal;
    if (!signal || older === null || loadingOlder) return;
    setLoadingOlder(true);
    setHistoryError(null);
    try {
      const page = await listAgentMessages(conversationId, { beforeId: older, signal });
      if (signal.aborted) return;
      if (list.current && page.items.length) previousOffset.current = list.current.scrollHeight - list.current.scrollTop;
      merge(page.items);
      setOlder(page.next_before_id);
    } catch (error) {
      if (!signal.aborted) setHistoryError(ApiError.from(error));
    } finally {
      if (!signal.aborted) setLoadingOlder(false);
    }
  }

  async function send(turn: AgentTurnRequest) {
    const signal = life.current?.signal;
    if (!signal || locked.current || serverBusy || loading || !historyAuthorized) return;
    locked.current = true;
    followBottom.current = true;
    saveAttempt(conversationId, turn);
    inDoubt.current = turn;
    setAttempt(turn);
    setInput('');
    setSendError(null);
    setSending(true);
    try {
      const reply = await sendAgentTurn(conversationId, turn, signal);
      if (signal.aborted) return;
      // The server allocated both message IDs and timestamps when it admitted the turn.
      merge([
        { ...reply.assistant, id: reply.user_message_id, role: 'user', content: turn.content, state: 'completed',
          verification_status: null, error_code: null, error_message: null },
        reply.assistant,
      ]);
    } catch (error) {
      if (signal.aborted) return;
      const apiError = ApiError.from(error);
      if (isUnconfirmed(apiError) && inDoubt.current?.request_key !== turn.request_key) return;
      setSendError({ key: turn.request_key, error: apiError });
      if (!isUnconfirmed(apiError) && apiError.code !== 'AGENT_CONVERSATION_BUSY') {
        clearAttempt(turn.request_key);
        setInput(turn.content);
      }
      if (apiError.code === 'AGENT_CONVERSATION_BUSY') setReload((value) => value + 1);
    } finally {
      locked.current = false;
      if (!signal.aborted) setSending(false);
    }
  }

  function submit() {
    const content = input.trim();
    if (!content || attempt || locked.current || serverBusy || loading || !historyAuthorized) return;
    void send({ content, request_key: crypto.randomUUID() });
  }

  return (
    <div className="flex h-[560px] flex-col gap-3">
      <div ref={list} role="log" aria-label={t('persistentAgentChat.conversationMessages')} aria-live="polite"
        onScroll={(event) => {
          const element = event.currentTarget;
          followBottom.current = element.scrollHeight - element.scrollTop - element.clientHeight < 50;
        }}
        className="min-h-0 flex-1 space-y-4 overflow-y-auto px-1 pb-2">
        {loading && <p role="status" className="text-caption text-ink-muted">{t('persistentAgentChat.loadingHistory')}</p>}
        {older !== null && (
          <button type="button" onClick={() => void loadOlder()} disabled={loadingOlder}
            className="mx-auto block rounded-control border border-line px-3 py-1.5 text-caption text-ink-secondary">
            {loadingOlder ? t('persistentAgentChat.loading') : t('persistentAgentChat.loadEarlierMessages')}
          </button>
        )}
        {historyError && <p role="alert" className="text-caption text-danger">
          {historyError.message}{' '}
          <button type="button" className="underline" onClick={() => setReload((value) => value + 1)}>{t('persistentAgentChat.reloadHistory')}</button>
        </p>}
        {!loading && !historyError && !messages.length && !attempt && (
          <div className="rounded-card border border-dashed border-line bg-surface-sunken p-5">
            <p className="text-subtitle font-medium text-ink">{t('persistentAgentChat.askAboutYourOwn')}</p>
            <p className="mt-1 text-caption text-ink-secondary">{t('persistentAgentChat.messagesSavedConversationRecent')}</p>
          </div>
        )}
        {messages.map((message) => {
          if (message.role === 'user') return <UserBubble key={message.id} content={message.content ?? ''} />;
          const [label, variant] = stateLabels()[message.state];
          return (
            <div key={message.id} className="w-full max-w-[92%] rounded-card border border-line bg-surface-raised px-4 py-3">
              <div className="mb-2 flex flex-wrap gap-2">
                <StatusBadge variant={variant}>{label}</StatusBadge>
                {message.state === 'completed' && message.verification_status && message.verification_status !== 'not_applicable' && (
                  <StatusBadge variant={message.verification_status === 'verified' ? 'neutral' : 'warning'}>
                    {VERIFICATION_LABEL[message.verification_status]}
                  </StatusBadge>
                )}
              </div>
              {(message.state === 'completed' || message.state === 'legacy') && message.content && <AgentAnswer content={message.content} />}
              {message.error_message && <p className="text-caption text-ink-secondary">{message.error_message}</p>}
              {inflight(message.state) && liveTools?.messageId === message.id && liveTools.items.length > 0 && (
                <ul aria-label={t('persistentAgentChat.toolStatusTurn')} className="text-caption text-ink-secondary">
                  {liveTools.items.map((tool) => <li key={tool.id}>{tool.tool_name} · {toolStateLabels()[tool.state]}</li>)}
                </ul>
              )}
              {message.state === 'completed' && message.plan_preview && message.request_key && (
                <PlanProposalCard preview={message.plan_preview} requestKey={message.request_key} />
              )}
              <ToolAudit message={message} />
            </div>
          );
        })}
        {historyAuthorized && attempt && (
          <>
            <UserBubble content={attempt.content} />
            <p role="status" className="text-caption text-ink-secondary">{sending ? t('persistentAgentChat.submitting') : t('persistentAgentChat.submissionResultPendingConfirmation')}</p>
          </>
        )}
        {pollError && <p role="alert" className="text-caption text-warning">{t('persistentAgentChat.unableCheckExecutionStatus', { message: pollError.message })}</p>}
      </div>
      {sendError && (
        <p role="alert" className="rounded-control border border-danger/25 bg-danger-soft px-3 py-2 text-caption text-danger">
          <strong>{sendError.error.code}</strong> · {sendError.error.message}
        </p>
      )}
      {historyAuthorized && attempt && !sending && !serverBusy && !loading && (
        <button type="button" onClick={() => void send(attempt)}
          className="self-start rounded-control border border-line px-3 py-1.5 text-caption text-ink-secondary">
          {t('persistentAgentChat.retryOriginalRequest')}
        </button>
      )}
      <form className="shrink-0" onSubmit={(event) => { event.preventDefault(); submit(); }}>
        <label htmlFor={inputId} className="sr-only">{t('persistentAgentChat.enterQuestionAboutYour')}</label>
        <textarea id={inputId} value={input} rows={2} maxLength={MAX_LENGTH}
          onChange={(event) => setInput(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
              event.preventDefault();
              submit();
            }
          }}
          placeholder={t('persistentAgentChat.typeQuestionEnterSend')}
          className="w-full resize-none rounded-control border border-line bg-surface px-3 py-2 text-body text-ink placeholder:text-ink-muted focus:border-accent focus:outline-none"
        />
        <div className="mt-2 flex items-center justify-between gap-3">
          <span className="text-caption text-ink-muted">{t('persistentAgentChat.readOnlyQueries', { length: input.length, MAX_LENGTH })}</span>
          <button type="submit" disabled={!input.trim() || sending || Boolean(attempt) || serverBusy || loading || !historyAuthorized}
            className="rounded-control bg-accent px-4 py-1.5 text-caption font-medium text-on-accent hover:opacity-90 disabled:opacity-40">
            {t('persistentAgentChat.send')}
          </button>
        </div>
      </form>
    </div>
  );
}
