/** COROS 出站网络设置：三档模式 + 分阶段连接测试。
 *
 * 为什么需要这块 UI：以前代理只能靠环境变量（RUNNERDATA_COROS_PROXY），
 * 用户必须自己 export 或改系统变量——产品现在自己负责这件事。
 *
 * 关键设计：**不把"代理连通"说成"同步可用"**。测试结果逐阶段展示，
 * 最后一阶段（MCP 服务）在没有令牌时明确写"未调用"。
 */
import { useCallback, useEffect, useState } from 'react';
import { ApiError, request } from '../../api/client';
import Card from '../../components/Card';
import { useI18n } from '../../i18n';

type Mode = 'auto' | 'direct' | 'manual';

interface EffectiveProxy {
  url: string | null;
  source: string;
  mode: string;
  display: string;
  direct: boolean;
}

interface NetworkView {
  mode: Mode;
  effective: EffectiveProxy;
  manual: { proxy: string | null; username: string | null; has_password: boolean };
  system_proxy: string | null;
  env_proxy: string | null;
  modes: Mode[];
}

interface TestStage {
  stage: string;
  ok: boolean;
  detail: string;
}

interface TestResult {
  stages: TestStage[];
  verdict: string;
  note?: string;
}

const MODE_LABEL: Record<Mode, string> = {
  auto: '自动检测',
  direct: '直接连接',
  manual: '手动代理',
};

export default function CorosNetworkSettings() {
  const { t } = useI18n();
  const [view, setView] = useState<NetworkView | null>(null);
  const [mode, setMode] = useState<Mode>('auto');
  const [proxy, setProxy] = useState('');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [test, setTest] = useState<TestResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);

  const load = useCallback(async () => {
    try {
      const data = await request<NetworkView>('/sources/coros/network');
      setView(data);
      setMode(data.mode);
      setProxy(data.manual.proxy ?? '');
      setUsername(data.manual.username ?? '');
      setError(null);
    } catch (cause) {
      setError(ApiError.from(cause));
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  const save = useCallback(async () => {
    setBusy(true);
    try {
      const data = await request<NetworkView>('/sources/coros/network', {
        method: 'PUT',
        body: { mode, proxy: mode === 'manual' ? proxy : undefined,
                username: mode === 'manual' ? username : undefined,
                password: mode === 'manual' && password ? password : undefined },
      });
      setView(data);
      setPassword('');
      setError(null);
      setTest(null);
    } catch (cause) {
      setError(ApiError.from(cause));
    } finally {
      setBusy(false);
    }
  }, [mode, proxy, username, password]);

  const runTest = useCallback(async () => {
    setBusy(true);
    try {
      setTest(await request<TestResult>('/sources/coros/network/test', { method: 'POST' }));
      setError(null);
    } catch (cause) {
      setError(ApiError.from(cause));
    } finally {
      setBusy(false);
    }
  }, []);

  return (
    <Card title={t('corosNetwork.title')} description={t('corosNetwork.description')}>
      {view && (
        <p className="mb-2 text-caption text-ink-secondary">
          {t('corosNetwork.effective')}：<span className="font-mono">{view.effective.display}</span>
          <span className="ml-2 text-ink-tertiary">（{view.effective.source}）</span>
        </p>
      )}

      <div role="group" aria-label={t('corosNetwork.mode')} className="mb-2 flex flex-wrap gap-2">
        {(['auto', 'direct', 'manual'] as Mode[]).map((item) => (
          <button key={item} type="button" aria-pressed={mode === item} disabled={busy}
            onClick={() => setMode(item)}
            className={`rounded-control px-2 py-1 text-[12px] ${
              mode === item ? 'bg-accent text-on-accent' : 'border border-line text-ink-secondary'
            }`}>
            {MODE_LABEL[item]}
          </button>
        ))}
      </div>

      {mode === 'manual' && (
        <div className="mb-2 grid gap-1 sm:grid-cols-3">
          <input aria-label={t('corosNetwork.proxy')} value={proxy} disabled={busy}
            placeholder="http://127.0.0.1:7897"
            onChange={(event) => setProxy(event.target.value)}
            className="rounded-control border border-line bg-surface px-2 py-1 text-[12px]" />
          <input aria-label={t('corosNetwork.username')} value={username} disabled={busy}
            placeholder={t('corosNetwork.usernameOptional')}
            onChange={(event) => setUsername(event.target.value)}
            className="rounded-control border border-line bg-surface px-2 py-1 text-[12px]" />
          <input aria-label={t('corosNetwork.password')} value={password} disabled={busy}
            type="password" placeholder={t('corosNetwork.passwordHint')}
            onChange={(event) => setPassword(event.target.value)}
            className="rounded-control border border-line bg-surface px-2 py-1 text-[12px]" />
        </div>
      )}

      <div className="flex flex-wrap gap-2">
        <button type="button" disabled={busy} onClick={() => void save()}
          className="rounded-control bg-accent px-3 py-1.5 text-caption text-on-accent disabled:opacity-50">
          {t('corosNetwork.save')}
        </button>
        <button type="button" disabled={busy} onClick={() => void runTest()}
          className="rounded-control border border-line px-3 py-1.5 text-caption">
          {t('corosNetwork.test')}
        </button>
        <button type="button" disabled={busy} onClick={() => { setMode('auto'); void save(); }}
          className="rounded-control border border-line px-3 py-1.5 text-caption">
          {t('corosNetwork.resetAuto')}
        </button>
      </div>

      {test && (
        <div className="mt-2 rounded-card border border-line bg-surface-sunken p-2 text-[12px]">
          <ul className="space-y-1">
            {test.stages.map((stage) => (
              <li key={stage.stage}>
                <span className={stage.ok ? 'text-success' : 'text-warning'}>
                  {stage.ok ? '✓' : '✗'}
                </span>{' '}
                <span className="font-medium">{stage.stage}</span>：{stage.detail}
              </li>
            ))}
          </ul>
          {test.note && <p className="mt-1 text-ink-tertiary">{test.note}</p>}
        </div>
      )}

      {view?.manual.has_password && (
        <p className="mt-1 text-[11px] text-ink-tertiary">{t('corosNetwork.passwordStored')}</p>
      )}
      {error && <p role="alert" className="mt-1 text-[12px] text-danger">{error.message}</p>}
    </Card>
  );
}
