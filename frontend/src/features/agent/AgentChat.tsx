import { useCallback, useEffect, useId, useRef, useState, type FormEvent, type KeyboardEvent } from 'react';

import { ApiError } from '../../api/client';
import {
  sendAgentMessage,
  type AgentChatResponse,
  type AgentToolCallTrace,
  type AgentVerification,
} from '../../api/agent';
import AgentAnswer from './AgentAnswer';
import { useI18n, translate } from '../../i18n';

interface ChatMessage {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  toolCalls?: AgentToolCallTrace[];
  verification?: AgentVerification;
  model?: string;
  truncatedToolCalls?: number;
}

const MAX_MESSAGE_LENGTH = 500;

/** 只作为输入引导；点击后直接发送，不预置任何伪造回答 */
function suggestions(): string[] {
  return [
    translate('agentChat.howManyKmHave'),
    translate('agentChat.whatWasMyAverage'),
    translate('agentChat.whatHappenedEachMy'),
    translate('agentChat.howHasMyAverage'),
    translate('agentChat.summarizeMyRecentTraining'),
  ];
}

let messageSeq = 0;
function nextMessageId(): string {
  messageSeq += 1;
  return `msg-${messageSeq}`;
}

function compactArguments(args: Record<string, unknown>): string {
  const text = Object.entries(args)
    .map(([key, value]) => `${key}=${typeof value === 'string' ? value : JSON.stringify(value)}`)
    .join(' ');
  return text.length > 72 ? `${text.slice(0, 72)}…` : text;
}

/** getter 在读取时按当前语言取文案；不要展开后缓存。 */
export const VERIFICATION_LABEL: Record<AgentVerification['status'], string> = {
  get verified() { return translate('agentChat.valuesVerified'); },
  get partial() { return translate('agentChat.someValuesFailedVerification'); },
  get failed() { return translate('agentChat.valueVerificationFailed'); },
  get not_applicable() { return translate('agentChat.noNumericClaimsIncluded'); },
};

/**
 * 对话区：无状态单轮问答。
 * - 不做本地历史持久化（刷新即清空），与后端 MVP 边界一致；
 * - 错误只展示后端归一化后的 code/message，不补业务数值；
 * - 工具调用只展示名称、状态、耗时与参数摘要。
 */
export default function AgentChat() {
  const { t } = useI18n();
  const inputId = useId();
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState('');
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const listRef = useRef<HTMLDivElement | null>(null);
  const controllerRef = useRef<AbortController | null>(null);
  const lastQuestionRef = useRef('');
  const mountedRef = useRef(true);
  const pendingRef = useRef(false);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      controllerRef.current?.abort();
    };
  }, []);

  useEffect(() => {
    const element = listRef.current;
    if (element && typeof element.scrollTo === 'function') {
      element.scrollTo({ top: element.scrollHeight, behavior: 'smooth' });
    }
  }, [messages, pending]);

  const ask = useCallback(async (question: string) => {
    const text = question.trim();
    if (!text || pendingRef.current) return;
    pendingRef.current = true;
    lastQuestionRef.current = text;

    const controller = new AbortController();
    controllerRef.current?.abort();
    controllerRef.current = controller;

    setMessages((previous) => [...previous, { id: nextMessageId(), role: 'user', content: text }]);
    setInput('');
    setError(null);
    setPending(true);

    try {
      const result: AgentChatResponse = await sendAgentMessage(text, { signal: controller.signal });
      if (!mountedRef.current) return;
      setMessages((previous) => [
        ...previous,
        {
          id: nextMessageId(),
          role: 'assistant',
          content: result.answer,
          toolCalls: result.tool_calls,
          verification: result.verification,
          model: result.model,
          truncatedToolCalls: result.truncated_tool_calls,
        },
      ]);
    } catch (cause) {
      if (!mountedRef.current) return;
      setError(ApiError.from(cause));
    } finally {
      pendingRef.current = false;
      if (mountedRef.current) setPending(false);
    }
  }, []);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    void ask(input);
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      void ask(input);
    }
  };

  const isEmpty = messages.length === 0 && !pending;

  return (
    <div className="flex h-[560px] flex-col">
      <div
        ref={listRef}
        className="min-h-0 flex-1 space-y-4 overflow-y-auto px-1 pb-4"
        aria-live="polite"
      >
        {isEmpty ? (
          <div className="flex h-full flex-col justify-center gap-4 rounded-card border border-dashed border-line bg-surface-sunken px-5 py-6">
            <div>
              <p className="text-subtitle font-medium text-ink">{t('persistentAgentChat.askAboutYourOwn')}</p>
              <p className="mt-1 text-caption text-ink-secondary">
                {t('agentChat.keyNumbersAnswerAccepted')}
              </p>
            </div>
            <div className="flex flex-wrap gap-2">
              {suggestions().map((question) => (
                <button
                  key={question}
                  type="button"
                  onClick={() => void ask(question)}
                  className="rounded-control border border-line bg-surface px-3 py-1.5 text-caption text-ink-secondary transition-colors hover:border-line-strong hover:text-ink"
                >
                  {question}
                </button>
              ))}
            </div>
          </div>
        ) : null}

        {messages.map((message) =>
          message.role === 'user' ? (
            <div key={message.id} className="flex justify-end">
              <div className="max-w-[85%] rounded-card border border-accent/25 bg-accent-soft px-4 py-3 text-body text-ink">
                <p className="whitespace-pre-wrap leading-relaxed">{message.content}</p>
              </div>
            </div>
          ) : (
            <div key={message.id} className="flex justify-start">
              <div className="w-full max-w-[92%] rounded-card border border-line bg-surface-raised px-4 py-3">
                <AgentAnswer content={message.content} />
                {message.verification && message.verification.status !== 'not_applicable' ? (
                  <div
                    className={`mt-3 rounded-control border px-2.5 py-2 text-[11px] ${
                      message.verification.status === 'verified'
                        ? 'border-line bg-surface-sunken text-ink-secondary'
                        : 'border-warning/30 bg-warning-soft text-warning'
                    }`}
                  >
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="font-medium">{VERIFICATION_LABEL[message.verification.status]}</span>
                      {message.verification.message ? <span>{message.verification.message}</span> : null}
                    </div>
                    {message.verification.items.length > 0 ? (
                      <div className="mt-1 flex flex-wrap gap-1.5">
                        {message.verification.items.map((item) => (
                          <span
                            key={`${message.id}-verification-${item.figure_id}`}
                            title={item.reason ?? undefined}
                            className="rounded-badge border border-line bg-surface px-1.5 py-0.5 text-ink-secondary"
                          >
                            {item.label}
                            {item.status === 'verified'
                              ? ` · ${item.display ?? t('agentChat.verified')}`
                              : t('agentChat.notVerified')}
                          </span>
                        ))}
                      </div>
                    ) : null}
                  </div>
                ) : null}
                {message.toolCalls && message.toolCalls.length > 0 ? (
                  <div className="mt-3 flex flex-wrap gap-1.5">
                    {message.toolCalls.map((tool, index) => (
                      <span
                        key={`${message.id}-tool-${index}`}
                        title={tool.error_message ?? compactArguments(tool.arguments)}
                        className="inline-flex max-w-full items-center gap-1.5 rounded-badge border border-line bg-surface-sunken px-2 py-0.5 text-[11px] text-ink-secondary"
                      >
                        <span
                          className={`h-1.5 w-1.5 shrink-0 rounded-full ${tool.ok ? 'bg-success' : 'bg-danger'}`}
                        />
                        <span className="truncate">{tool.name}</span>
                        <span className="shrink-0 text-ink-muted">{tool.duration_ms}ms</span>
                        {tool.ok ? null : (
                          <span className="shrink-0 text-danger">{tool.error_code ?? t('syncSummary.jobStatus.failed')}</span>
                        )}
                      </span>
                    ))}
                  </div>
                ) : null}
                {message.truncatedToolCalls && message.truncatedToolCalls > 0 ? (
                  <p className="mt-2 text-caption text-warning">
                    {t('agentChat.modelRequestedMoreTool', { truncatedToolCalls: message.truncatedToolCalls })}
                  </p>
                ) : null}
                <p className="mt-2 text-[11px] text-ink-muted">
                  {message.model ? t('llmStatusCard.model', { model: message.model }) : t('agentChat.modelAnswer')}
                  {message.toolCalls && message.toolCalls.length > 0
                    ? t('agentChat.toolsSourceDatabase', { length: message.toolCalls.length })
                    : ''}
                </p>
              </div>
            </div>
          ),
        )}

        {pending ? (
          <div className="flex justify-start">
            <div className="flex items-center gap-2 rounded-card border border-line bg-surface-raised px-4 py-3 text-caption text-ink-secondary">
              <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-accent" />
              {t('agentChat.queryingYourRealTraining')}
            </div>
          </div>
        ) : null}
      </div>

      {error ? (
        <div
          role="alert"
          className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-control border border-danger/25 bg-danger-soft px-3 py-2 text-caption text-danger"
        >
          <span>
            <span className="font-medium">{error.code}</span>
            {` · ${error.message}`}
            {error.code === 'LLM_NOT_CONFIGURED' ? t('agentChat.firstSetModelBase') : ''}
          </span>
          {lastQuestionRef.current && !pending ? (
            <button
              type="button"
              onClick={() => void ask(lastQuestionRef.current)}
              className="rounded-control border border-danger/30 px-2 py-1 text-caption text-danger hover:bg-danger/10"
            >
              {t('agentChat.resend')}
            </button>
          ) : null}
        </div>
      ) : null}

      <form onSubmit={submit} className="shrink-0">
        <label htmlFor={inputId} className="sr-only">
          {t('persistentAgentChat.enterQuestionAboutYour')}
        </label>
        <textarea
          id={inputId}
          value={input}
          rows={2}
          maxLength={MAX_MESSAGE_LENGTH}
          onChange={(event) => setInput(event.target.value)}
          onKeyDown={onKeyDown}
          placeholder={t('agentChat.exampleHowManyKm')}
          className="w-full resize-none rounded-control border border-line bg-surface px-3 py-2 text-body text-ink placeholder:text-ink-muted focus:border-accent focus:outline-none"
        />
        <div className="mt-2 flex items-center justify-between gap-3">
          <span className="text-caption text-ink-muted">
            {t('agentChat.readOnlyQueriesTraining', { length: input.length, MAX_MESSAGE_LENGTH })}
          </span>
          <button
            type="submit"
            disabled={pending || input.trim() === ''}
            className="rounded-control bg-accent px-4 py-1.5 text-caption font-medium text-on-accent transition-opacity hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-40"
          >
            {pending ? t('agentChat.querying') : t('persistentAgentChat.send')}
          </button>
        </div>
      </form>
    </div>
  );
}
