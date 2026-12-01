/** DSH Agent 工作台面板：提交任务 → 订阅真实执行事件 → 时间线展示。
 *
 * 设计约束（任务书「Agent 前端工作台」§4/§6）：
 * - 状态只来自后端转发的运行时事件，没有假进度；
 * - 工具调用以可展开卡片展示（默认折叠），不把底层 Schema 堆给普通用户；
 * - 失败/取消/审批都如实展示，不粉饰成成功。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import MarkdownReport from './MarkdownReport';
import { useI18n } from '../../i18n';
import { ApiError } from '../../api/client';
import {
  type AgentRun,
  type AgentRunEvent,
  getAgentRun,
  listAgentRuns,
  startAgentRun,
  watchAgentRun,
} from '../../api/agentRuns';
import StatusBadge from '../../components/StatusBadge';
import { decideAgentApproval, openAgentArtifact } from '../../api/agentPermission';

/** 从原生 write/edit 的结果里提取真实落盘路径（DSH 只给文本确认，没有产物事件）。 */
const ARTIFACT_PATH = /([A-Za-z]:[\\/][^\s"'<>|?*]+\.(?:md|csv|tsv|json|txt|ya?ml|log|html))/i;

function artifactOf(event: AgentRunEvent): string | null {
  if (event.type !== 'tool_call_completed') return null;
  const tool = (event.tool ?? '').split('__').slice(-1)[0];
  if (tool !== 'write' && tool !== 'edit') return null;
  const match = ARTIFACT_PATH.exec(event.summary ?? '');
  return match ? match[1] : null;
}

interface TimelineItem {
  key: string;
  event: AgentRunEvent;
}


interface Props {
  conversationId?: number | null;
  onTaskChange?: (task: { runId: string | null; step: number | null; status: string }) => void;
}

export default function AgentRunPanel({ conversationId = null, onTaskChange }: Props = {}) {
  const { t } = useI18n();
  const [prompt, setPrompt] = useState('');
  const [run, setRun] = useState<AgentRun | null>(null);
  const [items, setItems] = useState<TimelineItem[]>([]);
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);
  const [history, setHistory] = useState<AgentRun[]>([]);
  const abortRef = useRef<AbortController | null>(null);
  const seq = useRef(0);
  // 待审批请求：只来自后端的真实 approval/request，不问就不显示。
  const [approvals, setApprovals] = useState<Record<string, { tool?: string; reason?: string }>>({});

  useEffect(() => {
    const controller = new AbortController();
    void (async () => {
      try {
        setHistory(await listAgentRuns(10, { signal: controller.signal, conversationId: conversationId ?? undefined }));
      } catch {
        // 历史读取失败不影响发起新任务；错误在提交时才提示。
      }
    })();
    return () => {
      controller.abort();
      abortRef.current?.abort();
    };
  }, []);

  const openHistory = useCallback(async (runId: string) => {
    try {
      const restored = await getAgentRun(runId);
      setRun(restored);
      seq.current = restored.events.length;
      setItems(restored.events.map((event, index) => ({ key: `${index}-${event.type}`, event })));
      setError(null);
    } catch (cause) {
      setError(ApiError.from(cause));
    }
  }, []);

  const push = useCallback((event: AgentRunEvent) => {
    seq.current += 1;
    setItems((previous) => [...previous, { key: `${seq.current}-${event.type}`, event }]);
    if (event.type === 'approval_required' && event.request_id) {
      setApprovals((previous) => ({
        ...previous,
        [event.request_id as string]: { tool: event.tool, reason: event.reason },
      }));
    }
    if ((event.type === 'approval_settled' || event.type === 'approval_denied_automatic')
      && event.request_id) {
      setApprovals((previous) => {
        const next = { ...previous };
        delete next[event.request_id as string];
        return next;
      });
    }
    if (onTaskChange) {
      const status = event.type === 'run_completed' ? 'completed'
        : event.type === 'run_failed' ? 'failed'
          : event.type === 'tool_call_started' ? 'running' : 'running';
      onTaskChange({ runId: run?.run_id ?? null, step: event.step ?? null, status });
    }
  }, [onTaskChange, run?.run_id]);

  const submit = useCallback(async () => {
    const text = prompt.trim();
    if (!text || busy) return;
    setError(null);
    setItems([]);
    setRun(null);
    setBusy(true);
    const controller = new AbortController();
    abortRef.current = controller;
    try {
      const started = await startAgentRun(text, { signal: controller.signal, conversationId });
      setRun(started);
      onTaskChange?.({ runId: started.run_id, step: null, status: started.status });
      for (const event of started.events) push(event);
      setPrompt('');
      await watchAgentRun(started.run_id, push, controller.signal);
    } catch (cause) {
      setError(ApiError.from(cause));
    } finally {
      setBusy(false);
      abortRef.current = null;
    }
  }, [busy, prompt, push]);

  const decide = useCallback(async (requestId: string, decision: 'allow' | 'deny') => {
    const runId = run?.run_id;
    if (!runId) return;
    try {
      await decideAgentApproval(runId, requestId, decision);
    } catch (cause) {
      setError(ApiError.from(cause));
    } finally {
      setApprovals((previous) => {
        const next = { ...previous };
        delete next[requestId];
        return next;
      });
    }
  }, [run?.run_id]);

  const cancel = useCallback(() => {
    abortRef.current?.abort();
    setBusy(false);
  }, []);

  const answer = [...items].reverse().find((item) => item.event.type === 'answer')?.event.text
    ?? run?.final_text ?? '';

  // 按执行步骤分组：工具调用不再逐个铺开，而是折叠进步骤里，默认只展开当前步骤。
  const steps = useMemo(() => {
    const map = new Map<number, { step: number; tools: typeof items; status: string }>();
    for (const item of items) {
      const event = item.event;
      if (!event.type.startsWith('tool_call')
        && event.type !== 'approval_required'
        && event.type !== 'approval_denied_automatic') continue;
      const step = event.step ?? 1;
      const bucket = map.get(step) ?? { step, tools: [], status: 'done' };
      bucket.tools.push(item);
      if (event.type === 'tool_call_started') bucket.status = 'running';
      if (event.type === 'tool_call_failed') bucket.status = 'failed';
      map.set(step, bucket);
    }
    return [...map.values()].sort((left, right) => left.step - right.step);
  }, [items]);
  const currentStep = steps.length ? steps[steps.length - 1].step : null;
  const terminal = [...items].reverse().find(
    (item) => item.event.type === 'run_completed' || item.event.type === 'run_failed');
  const terminalText = terminal
    ? (terminal.event.type === 'run_completed'
      ? t('agentRun.completed', { reason: terminal.event.finish_reason ?? '-' })
      : t('agentRun.failed', { message: terminal.event.message ?? '-' }))
    : null;
  const toolCount = steps.reduce((total, group) => total + group.tools.filter(
    (item) => item.event.type === 'tool_call_started').length, 0);
  // 文件产物：只认"工具确实回传了绝对路径"的写入，绝不把纯文本回答伪装成文件。
  const artifacts = [...new Set(items.map((item) => artifactOf(item.event)).filter(
    (value): value is string => Boolean(value)))];

  return (
    <div className="flex flex-col gap-4">
      {history.length > 0 && (
        <details className="rounded-card border border-line bg-surface-sunken p-2 text-caption">
          <summary className="cursor-pointer font-medium">{t('agentRun.historyTitle', { count: String(history.length) })}</summary>
          <ul className="mt-2 space-y-1">
            {history.map((item) => (
              <li key={item.run_id}>
                <button type="button" className="w-full truncate text-left hover:text-accent"
                  onClick={() => void openHistory(item.run_id)}>
                  <span className="mr-2 text-ink-tertiary">{item.status}</span>
                  {(item.final_text || item.run_id).slice(0, 60)}
                </button>
              </li>
            ))}
          </ul>
        </details>
      )}

      <label className="flex flex-col gap-2 text-body">
        <span className="text-caption text-ink-secondary">{t('agentRun.promptLabel')}</span>
        <textarea
          aria-label={t('agentRun.promptLabel')}
          className="min-h-[5rem] w-full rounded-card border border-line bg-surface p-3 text-body"
          value={prompt}
          placeholder={t('agentRun.promptPlaceholder')}
          onChange={(event) => setPrompt(event.target.value)}
          disabled={busy}
        />
      </label>

      <div className="flex items-center gap-2">
        <button
          type="button"
          className="rounded-control bg-accent px-3 py-1.5 text-caption font-medium text-on-accent disabled:opacity-50"
          onClick={() => void submit()}
          disabled={busy || prompt.trim().length === 0}
        >
          {busy ? t('agentRun.running') : t('agentRun.send')}
        </button>
        {busy && (
          <button type="button" className="rounded-control border border-line px-3 py-1.5 text-caption"
            onClick={cancel}>
            {t('agentRun.cancel')}
          </button>
        )}
        {run && <StatusBadge variant={run.status === 'completed' ? 'success' : run.status === 'failed' ? 'danger' : 'neutral'}>
          {t(`agentRun.status_${run.status}`)}
        </StatusBadge>}
      </div>

      {error && (
        <p role="alert" className="rounded-card border border-danger-line bg-danger-surface p-3 text-caption text-danger">
          {error.code}: {error.message}
        </p>
      )}

      {Object.entries(approvals).length > 0 && (
        <section className="rounded-card border border-warning-line bg-warning-surface p-3">
          <h3 className="text-caption font-medium text-ink">{t('agentRun.approvalTitle')}</h3>
          <ul className="mt-1 space-y-2">
            {Object.entries(approvals).map(([requestId, info]) => (
              <li key={requestId} className="text-[12px]">
                <p className="text-ink">
                  {t('agentRun.approvalTool', { tool: info.tool ?? '-' })}
                </p>
                {info.reason && (
                  <p className="mt-0.5 break-all text-ink-secondary">{info.reason}</p>
                )}
                <div className="mt-1 flex gap-2">
                  <button type="button"
                    className="rounded-control bg-accent px-2 py-1 text-[11px] text-on-accent"
                    onClick={() => void decide(requestId, 'allow')}>
                    {t('agentRun.approvalAllowOnce')}
                  </button>
                  <button type="button"
                    className="rounded-control border border-line px-2 py-1 text-[11px]"
                    onClick={() => void decide(requestId, 'deny')}>
                    {t('agentRun.approvalReject')}
                  </button>
                </div>
              </li>
            ))}
          </ul>
        </section>
      )}

      {steps.length > 0 && (
        <div className="mb-3 rounded-card border border-line bg-surface-sunken p-2">
          <div className="flex flex-wrap items-center gap-3 text-caption text-ink-secondary">
            <span className="font-medium text-ink">{t('agentRun.timeline')}</span>
            <span>{t('agentRun.stepsCount', { count: String(steps.length) })}</span>
            <span>{t('agentRun.toolsCount', { count: String(toolCount) })}</span>
          </div>
          <ol className="mt-2 space-y-1">
            {steps.map((group) => (
              <li key={group.step}>
                <details open={group.step === currentStep} className="rounded border border-line bg-surface px-2 py-1">
                  <summary className="cursor-pointer text-caption text-ink">
                    {t('agentRun.stepLabel', { step: String(group.step) })}
                    <span className="ml-2 text-ink-tertiary">
                      {t('agentRun.toolsCount', { count: String(group.tools.filter(
                        (item) => item.event.type === 'tool_call_started').length) })}
                    </span>
                    {group.status === 'running' && (
                      <span className="ml-2 text-accent">{t('agentRun.running')}</span>
                    )}
                    {group.status === 'failed' && (
                      <span className="ml-2 text-danger">{t('agentRun.stepFailed')}</span>
                    )}
                  </summary>
                  <ul className="mt-1 space-y-1">
                    {group.tools.map((item) => {
                      const event = item.event;
                      if (event.type === 'tool_call_started') {
                        return (
                          <li key={item.key} className="text-caption text-ink-secondary">
                            <span className="font-mono text-[12px] text-ink">{(event.tool ?? '').split('__').slice(-1)[0] || '—'}</span>
                            <span className="ml-2 text-ink-tertiary">{t('agentRun.toolRunning')}</span>
                            {event.summary && (
                              <details className="mt-0.5">
                                <summary className="cursor-pointer text-[11px] text-ink-tertiary">
                                  {t('agentRun.showArguments')}
                                </summary>
                                <pre className="mt-1 overflow-x-auto whitespace-pre-wrap break-all text-[11px] text-ink-tertiary">
                                  {event.summary}
                                </pre>
                              </details>
                            )}
                          </li>
                        );
                      }
                      if (event.type === 'tool_call_completed' || event.type === 'tool_call_failed') {
                        const ok = event.type === 'tool_call_completed';
                        return (
                          <li key={item.key} className="text-caption">
                            <span className="font-mono text-[12px] text-ink">{(event.tool ?? '').split('__').slice(-1)[0] || '—'}</span>
                            <span className={`ml-2 ${ok ? 'text-success' : 'text-danger'}`}>
                              {ok ? t('agentRun.toolDone') : t('agentRun.toolFailed')}
                            </span>
                            {typeof (event as { duration_ms?: number }).duration_ms === 'number' && (
                              <span className="ml-2 text-[11px] text-ink-tertiary">{(event as { duration_ms?: number }).duration_ms} ms</span>
                            )}
                            {event.summary && (
                              <details className="mt-0.5">
                                <summary className="cursor-pointer text-[11px] text-ink-tertiary">
                                  {t('agentRun.showResult')}
                                </summary>
                                <pre className="mt-1 overflow-x-auto whitespace-pre-wrap break-all text-[11px] text-ink-secondary">
                                  {event.summary}
                                </pre>
                              </details>
                            )}
                          </li>
                        );
                      }
                      return (
                        <li key={item.key} className="text-caption text-warning">
                          {t('agentRun.approvalRequired', { tool: event.tool ?? '?' })}
                        </li>
                      );
                    })}
                  </ul>
                </details>
              </li>
            ))}
          </ol>
        </div>
      )}

      {terminalText && (
        <p className={`mb-2 text-caption ${terminal?.event.type === 'run_failed' ? 'text-danger' : 'text-ink-secondary'}`}>
          {terminalText}
        </p>
      )}

      {artifacts.length > 0 && (
        <section className="rounded-card border border-line bg-surface p-3">
          <h3 className="text-caption font-medium text-ink">{t('agentRun.artifacts')}</h3>
          <ul className="mt-1 space-y-1">
            {artifacts.map((path) => (
              <li key={path} className="flex flex-wrap items-center gap-2 text-[12px]">
                <span className="font-mono break-all text-ink-secondary">{path}</span>
                <button
                  type="button"
                  className="rounded-control border border-line px-2 py-0.5 text-[11px] hover:text-accent"
                  onClick={() => { void openAgentArtifact(path).catch(() => undefined); }}
                >
                  {t('agentRun.artifactReveal')}
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}

      {answer && (
        <section className="rounded-card border border-line bg-surface p-3">
          <h3 className="text-subtitle font-medium text-ink">{t('agentRun.answer')}</h3>
          <div className="mt-2">
            <MarkdownReport text={answer} />
          </div>
        </section>
      )}
    </div>
  );
}
