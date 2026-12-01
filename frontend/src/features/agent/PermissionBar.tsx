/** 权限模式条：显示当前模式、授权范围，并允许切换。
 *
 * 三条硬约束（来自运行时实测，见 `DSH_NATIVE_CAPABILITY_AUDIT.md`）：
 * 1. 模式只映射到 DSH 原生 sandbox（read-only / workspace-write / danger-full-access），
 *    不在前端另做判断；
 * 2. 本运行时没有权限 RPC，切换**下一个任务**才生效，界面直说，不假装即时；
 * 3. 本运行时的 SDK 通道没有审批桥，所以不显示"待审批"入口——宁可不显示，
 *    也不给用户一个点不动的按钮。
 */
import { useCallback, useEffect, useState } from 'react';
import { useI18n } from '../../i18n';
import { ApiError } from '../../api/client';
import {
  type AgentPermission,
  type AgentPermissionMode,
  getAgentPermission,
  pickAgentWorkspace,
  setAgentPermission,
} from '../../api/agentPermission';

export default function PermissionBar() {
  const { t } = useI18n();
  const [state, setState] = useState<AgentPermission | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [saving, setSaving] = useState(false);
  // 授权目录：默认只读展示，点"更改"才出现输入框（不存在原生目录对话框时最诚实的做法）。
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState('');

  const load = useCallback(async (signal?: AbortSignal) => {
    try {
      setState(await getAgentPermission(signal));
      setError(null);
    } catch (cause) {
      if (!signal?.aborted) setError(ApiError.from(cause));
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    return () => controller.abort();
  }, [load]);

  const choose = useCallback(async (mode: AgentPermissionMode) => {
    if (saving || state?.mode === mode) return;
    setSaving(true);
    try {
      setState(await setAgentPermission(mode));
      setError(null);
    } catch (cause) {
      setError(ApiError.from(cause));
    } finally {
      setSaving(false);
    }
  }, [saving, state?.mode]);

  const browse = useCallback(async () => {
    if (saving) return;
    try {
      const picked = await pickAgentWorkspace();
      setDraft(picked.path);
      setEditing(true);
      setError(null);
    } catch (cause) {
      // 无交互会话时系统对话框弹不出来：明确告诉用户，并回退到手动输入。
      setError(ApiError.from(cause));
      setEditing(true);
    }
  }, [saving]);

  const saveWorkspace = useCallback(async (workspace: string) => {
    if (saving || !state) return;
    setSaving(true);
    try {
      setState(await setAgentPermission(state.mode, workspace));
      setEditing(false);
      setError(null);
    } catch (cause) {
      setError(ApiError.from(cause));
    } finally {
      setSaving(false);
    }
  }, [saving, state]);

  if (error && !state) {
    return (
      <p role="alert" className="text-caption text-danger">
        {t('agentPermission.loadFailed')}: {error.message}
      </p>
    );
  }
  if (!state) return null;

  return (
    <div className="rounded-card border border-line bg-surface-sunken p-2">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-caption font-medium text-ink">{t('agentPermission.title')}</span>
        <div role="group" aria-label={t('agentPermission.title')} className="flex gap-1">
          {state.modes.map((option) => {
            const active = option.mode === state.mode;
            return (
              <button
                key={option.mode}
                type="button"
                aria-pressed={active}
                disabled={saving}
                title={option.description}
                onClick={() => void choose(option.mode)}
                className={`rounded-control px-2 py-1 text-[12px] ${
                  active
                    ? 'bg-accent text-on-accent'
                    : 'border border-line bg-surface text-ink-secondary hover:text-ink'
                }`}
              >
                {option.label}
              </button>
            );
          })}
        </div>
        <span className="font-mono text-[11px] text-ink-tertiary">{state.sandbox}</span>
      </div>
      {editing ? (
        <div className="mt-1 flex flex-wrap items-center gap-1">
          <input
            aria-label={t('agentPermission.workspaceInput')}
            className="min-w-0 flex-1 rounded-control border border-line bg-surface px-2 py-1 font-mono text-[11px]"
            value={draft}
            placeholder={state.workspace}
            onChange={(event) => setDraft(event.target.value)}
          />
          <button type="button" disabled={saving || draft.trim().length === 0}
            className="rounded-control bg-accent px-2 py-1 text-[11px] text-on-accent disabled:opacity-50"
            onClick={() => void saveWorkspace(draft.trim())}>
            {t('agentPermission.saveWorkspace')}
          </button>
          <button type="button" disabled={saving}
            className="rounded-control border border-line px-2 py-1 text-[11px]"
            onClick={() => void browse()}>
            {t('agentPermission.browse')}
          </button>
          <button type="button" disabled={saving}
            className="rounded-control border border-line px-2 py-1 text-[11px]"
            onClick={() => void saveWorkspace('')}>
            {t('agentPermission.resetWorkspace')}
          </button>
          <button type="button" className="px-1 text-[11px] text-ink-tertiary"
            onClick={() => setEditing(false)}>
            {t('agentPermission.cancel')}
          </button>
        </div>
      ) : (
        <p className="mt-1 flex flex-wrap items-center gap-2 text-[11px] text-ink-tertiary">
          <span className="break-all">{t('agentPermission.workspace', { path: state.workspace })}</span>
          <button type="button" className="rounded-control border border-line px-2 py-0.5 text-[11px]"
            onClick={() => { setDraft(state.workspace); setEditing(true); }}>
            {t('agentPermission.changeWorkspace')}
          </button>
        </p>
      )}
      <p className="mt-0.5 text-[11px] text-ink-tertiary">
        {state.restart_required
          ? t('agentPermission.restartPending')
          : t('agentPermission.appliesNextRun')}
      </p>
      {error && (
        <p role="alert" className="mt-0.5 text-[11px] text-danger">{error.message}</p>
      )}
      {!state.full_access_enabled && (
        <p className="mt-0.5 text-[11px] text-ink-tertiary">{t('agentPermission.fullAccessUnreleased')}</p>
      )}
      {!state.approval_channel && (
        <p className="mt-0.5 text-[11px] text-ink-tertiary">{t('agentPermission.noApprovalChannel')}</p>
      )}
    </div>
  );
}
