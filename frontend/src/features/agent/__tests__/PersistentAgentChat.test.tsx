import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AgentConversation, AgentConversationMessage, AgentTurnRequest } from '../../../api/agent';
import AgentPage from '../../../pages/AgentPage';

const Z = '2026-11-24T04:00:00Z';
const SERVER_KEY = '194d46d9-bf2a-46b6-9b69-e8d34af05837';
const BASE = '/api/v1/agent';

function conversation(id: number): AgentConversation {
  return { id, title: id === 1 ? '晨跑' : id === 2 ? '间歇跑' : null, busy: false, created_at: Z, updated_at: Z };
}

function message(overrides: Partial<AgentConversationMessage> = {}): AgentConversationMessage {
  return {
    id: 2, conversation_id: 1, request_key: SERVER_KEY, role: 'assistant', state: 'completed',
    content: null, created_at: Z, verification_status: null, error_code: null, error_message: null,
    ...overrides,
  };
}

function json(value: unknown, status = 200) {
  return new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } });
}

function history(items: AgentConversationMessage[] = [], older: number | null = null) {
  return json({ items, next_before_id: older });
}

type RequestHandler = (url: URL, method: string, init?: RequestInit) => Response | Promise<Response>;

function fakeApi(handler: RequestHandler) {
  const requests: { url: URL; method: string; body: unknown }[] = [];
  const fetcher = vi.fn(async (input: string, init?: RequestInit) => {
    const url = new URL(input, 'http://localhost');
    const method = init?.method ?? 'GET';
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) as unknown : null;
    requests.push({ url, method, body });
    if (url.pathname === `${BASE}/tools`) return json({ total: 0, items: [] });
    return handler(url, method, init);
  });
  vi.stubGlobal('fetch', fetcher);
  return requests;
}

function CurrentUrl() {
  return <output data-testid="location">{useLocation().search}</output>;
}

function openAgent(path = '/agent?conversation=1') {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <AgentPage />
      <CurrentUrl />
    </MemoryRouter>,
  );
}

async function readyToAsk(text: string) {
  const input = await screen.findByLabelText('输入训练数据问题');
  fireEvent.change(input, { target: { value: text } });
  const send = screen.getByRole('button', { name: '发送' });
  await waitFor(() => expect(send).toBeEnabled());
  return send;
}

beforeEach(() => sessionStorage.clear());
afterEach(() => vi.unstubAllGlobals());

describe('Agent 持久会话', () => {
  it('读取会话列表，创建后自动选中并加载服务端历史', async () => {
    const items = [conversation(1)];
    const requests = fakeApi((url, method) => {
      if (url.pathname === `${BASE}/conversations` && method === 'POST') {
        const created = conversation(3);
        items.unshift(created);
        return json(created, 201);
      }
      if (url.pathname.endsWith('/messages')) return history();
      return json({ items, next_cursor: null });
    });
    openAgent('/agent');
    expect(await screen.findByRole('button', { name: /晨跑/ })).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: '新建会话' }));
    await waitFor(() => expect(screen.getByRole('button', { name: /会话 3/ })).toHaveAttribute('aria-current', 'true'));
    expect(screen.getByTestId('location')).toHaveTextContent('?conversation=3');
    await waitFor(() => expect(requests.some(({ url }) => url.pathname.endsWith('/3/messages'))).toBe(true));
  });

  it('切换会话、恢复链接并按服务端游标读取更早消息', async () => {
    const requests = fakeApi((url) => {
      if (url.pathname.endsWith('/conversations')) return json({ items: [conversation(1), conversation(2)], next_cursor: null });
      if (url.pathname.endsWith('/2/messages')) return history([message({ id: 10, conversation_id: 2, content: '间歇跑回答' })]);
      return url.searchParams.has('before_id')
        ? history([message({ id: 1, role: 'user', content: '早期问题' })])
        : history([message({ content: '晨跑历史' })], 2);
    });
    const first = openAgent();
    expect(await screen.findByText('晨跑历史')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: '加载更早消息' }));
    const log = screen.getByRole('log');
    expect(await within(log).findByText('早期问题')).toBeVisible();
    expect(requests.some(({ url }) => url.searchParams.get('before_id') === '2')).toBe(true);
    fireEvent.click(screen.getByRole('button', { name: /间歇跑/ }));
    expect(await screen.findByText('间歇跑回答')).toBeVisible();
    expect(screen.queryByText('晨跑历史')).not.toBeInTheDocument();
    const query = screen.getByTestId('location').textContent;
    first.unmount();
    openAgent(`/agent${query}`);
    expect(await screen.findByText('间歇跑回答')).toBeVisible();
    expect(requests.every(({ method }) => method === 'GET')).toBe(true);
  });

  it('持久 POST 返回完成，显示原核验状态和按回答读取的工具摘要', async () => {
    let sent = 0;
    const requests = fakeApi((url, method, init) => {
      if (url.pathname.endsWith('/conversations')) return json({ items: [conversation(1)], next_cursor: null });
      if (url.pathname.endsWith('/tool-calls')) return json({
        items: [{ id: 22, assistant_message_id: 2, tool_name: 'stats_compute', state: 'ok', error_code: null,
          duration_ms: 12, created_at: Z, started_at: Z, summary: { items_shown: 1, truncated: false } }],
        next_before_id: null,
      });
      if (method !== 'POST') return history();
      const turn = JSON.parse(String(init?.body)) as AgentTurnRequest;
      sent += 1;
      return json({ user_message_id: sent * 2 - 1, assistant: message({
        id: sent * 2, content: `已核验的回答 ${sent}`, verification_status: 'verified', request_key: turn.request_key,
      }) });
    });
    openAgent();
    fireEvent.click(await readyToAsk('总跑量多少'));
    expect(await screen.findByText('已核验的回答 1')).toBeVisible();
    expect(screen.getByText('已完成')).toBeVisible();
    expect(screen.getByText('数值已核验')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: '工具调用' }));
    expect(await screen.findByText('stats_compute')).toBeVisible();
    expect(screen.getByText('12ms')).toBeVisible();
    expect(requests.find(({ url }) => url.pathname.endsWith('/tool-calls'))?.url.searchParams.get('conversation_id')).toBe('1');
    fireEvent.click(await readyToAsk('上周呢'));
    expect(await screen.findByText('已核验的回答 2')).toBeVisible();
    const posts = requests.filter(({ method }) => method === 'POST');
    expect(posts).toHaveLength(2);
    expect((posts[0].body as AgentTurnRequest).request_key).not.toBe((posts[1].body as AgentTurnRequest).request_key);
  });

  it('202 先显示 pending，再通过 GET 呈现 running 和 completed', async () => {
    let key = '';
    let polls = 0;
    const requests = fakeApi((url, method, init) => {
      if (url.pathname.endsWith('/conversations')) return json({ items: [conversation(1)], next_cursor: null });
      if (method === 'POST') {
        key = (JSON.parse(String(init?.body)) as AgentTurnRequest).request_key;
        return json({ user_message_id: 1, assistant: message({ request_key: key, state: 'pending' }) }, 202);
      }
      if (url.pathname.endsWith('/turn-events')) return json({}, 404);
      if (!url.searchParams.has('request_key')) return history();
      polls += 1;
      return history([message({ request_key: key, state: polls === 1 ? 'running' : 'completed',
        content: polls === 1 ? null : '后台完成查询' })]);
    });
    openAgent();
    fireEvent.click(await readyToAsk('异步问题'));
    expect(await screen.findByText('待执行')).toBeVisible();
    expect(await screen.findByText('正在执行', {}, { timeout: 4_000 })).toBeVisible();
    expect(await screen.findByText('后台完成查询', {}, { timeout: 4_000 })).toBeVisible();
    expect(requests.filter(({ method }) => method === 'POST')).toHaveLength(1);
    expect(requests.filter(({ url }) => url.pathname.endsWith('/messages') && url.searchParams.get('request_key') === key)).toHaveLength(2);
  });

  it('通过原请求键重连 SSE，并用服务端快照还原回答和工具状态', async () => {
    let streams = 0;
    const requests = fakeApi((url) => {
      if (url.pathname.endsWith('/turn-events')) {
        expect(url.searchParams.get('request_key')).toBe(SERVER_KEY);
        streams += 1;
        const assistant = streams === 1 ? message({ state: 'running' }) : message({ content: '服务端已保存' });
        const user = message({ id: 1, role: 'user', content: '恢复原问题' });
        return new Response('event: snapshot\ndata: ' + JSON.stringify({
          assistant, user, tools: [{ id: 4, tool_name: 'activities_query', state: 'running' }],
        }) + '\n\nevent: ' + (streams === 1 ? 'reconnect' : 'done') + '\ndata: {}\n\n', {
          headers: { 'Content-Type': 'text/event-stream' },
        });
      }
      if (url.pathname.endsWith('/messages')) return history([message({ state: 'running' })]);
      return json({ items: [conversation(1)], next_cursor: null });
    });
    openAgent();
    expect(await screen.findByRole('list', { name: '本轮工具状态' })).toHaveTextContent('activities_query');
    expect(await screen.findByText('服务端已保存', {}, { timeout: 4000 })).toBeVisible();
    expect(screen.getByText('恢复原问题')).toBeVisible();
    expect(streams).toBe(2);
    expect(requests.filter((request) => request.method === 'POST')).toHaveLength(0);
  });

  it('已提交的失败和未知记录不会展示成成功', async () => {
    fakeApi((url) => url.pathname.endsWith('/conversations')
      ? json({ items: [conversation(1)], next_cursor: null })
      : history([
        message({ id: 2, state: 'failed', error_message: '模型服务暂未返回可用回答' }),
        message({ id: 4, state: 'unknown', error_message: '本轮执行无法确认' }),
      ]));
    openAgent();
    expect(await screen.findByText('执行失败')).toBeVisible();
    expect(screen.getByText('执行结果未知')).toBeVisible();
    expect(screen.getByText('本轮执行无法确认')).toBeVisible();
    expect(screen.queryByText('已完成')).not.toBeInTheDocument();
  });

  it('展示 409 的错误码和可读信息，保留问题供重新编辑', async () => {
    const requests = fakeApi((url, method) => {
      if (url.pathname.endsWith('/conversations')) return json({ items: [conversation(1)], next_cursor: null });
      return method === 'POST' ? json({ code: 'AGENT_TURN_INCOMPLETE', message: '原请求的消息记录不完整' }, 409) : history();
    });
    openAgent();
    fireEvent.click(await readyToAsk('冲突问题'));
    expect(await screen.findByRole('alert')).toHaveTextContent('AGENT_TURN_INCOMPLETE · 原请求的消息记录不完整');
    expect(screen.getByLabelText('输入训练数据问题')).toHaveValue('冲突问题');
    expect(screen.queryByRole('button', { name: '重试原请求' })).not.toBeInTheDocument();
    expect(requests.filter(({ method }) => method === 'POST')).toHaveLength(1);
  });

  it('网络失败后保留原请求键，刷新不自动 POST，手动重试复用原正文和键', async () => {
    let sends = 0;
    const requests = fakeApi((url, method, init) => {
      if (url.pathname.endsWith('/conversations')) return json({ items: [conversation(1)], next_cursor: null });
      if (method !== 'POST') return history();
      sends += 1;
      if (sends === 1) throw new Error('network failure');
      return json({ user_message_id: 1, assistant: message({
        request_key: (JSON.parse(String(init?.body)) as AgentTurnRequest).request_key, content: '重试已完成',
      }) });
    });
    const first = openAgent();
    fireEvent.click(await readyToAsk('保留同一问题'));
    expect(await screen.findByRole('alert')).toHaveTextContent('NETWORK_ERROR');
    first.unmount();
    openAgent();
    const retry = await screen.findByRole('button', { name: '重试原请求' });
    expect(sends).toBe(1);
    fireEvent.click(retry);
    expect(await screen.findByText('重试已完成')).toBeVisible();
    const posts = requests.filter(({ method }) => method === 'POST');
    expect(posts).toHaveLength(2);
    expect(posts[1].body).toEqual(posts[0].body);
  });

  it('重开正在运行的会话以 GET 恢复状态', async () => {
    const requests = fakeApi((url) => {
      if (url.pathname.endsWith('/conversations')) return json({ items: [conversation(1)], next_cursor: null });
      return url.searchParams.has('request_key')
        ? history([message({ content: '刷新恢复后的回答' })])
        : history([message({ state: 'running' })]);
    });
    openAgent();
    expect(await screen.findByText('正在执行')).toBeVisible();
    expect(await screen.findByText('刷新恢复后的回答', {}, { timeout: 4_000 })).toBeVisible();
    expect(requests.every(({ method }) => method === 'GET')).toBe(true);
  });

  it('会话授权读取被拒绝时不展示本标签页暂存的旧问题', async () => {
    sessionStorage.setItem('runnerdata:agent:unconfirmed:1', JSON.stringify({
      request_key: crypto.randomUUID(), content: '上一身份未确认的提问',
    }));
    const requests = fakeApi((url) => url.pathname.endsWith('/conversations')
      ? json({ items: [], next_cursor: null })
      : json({ code: 'NOT_FOUND', message: '会话不存在' }, 404));
    openAgent();
    expect(await screen.findByRole('alert')).toHaveTextContent('会话不存在');
    expect(screen.queryByText('上一身份未确认的提问')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '重试原请求' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '发送' })).toBeDisabled();
    expect(requests.filter(({ url }) => url.searchParams.has('request_key'))).toHaveLength(0);
  });

  it('切换时旧会话的迟到响应不会进入当前会话', async () => {
    let release!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => { release = resolve; });
    fakeApi((url) => {
      if (url.pathname.endsWith('/conversations')) return json({ items: [conversation(1), conversation(2)], next_cursor: null });
      return url.pathname.endsWith('/1/messages') ? pending : history([message({ id: 10, content: '新会话记录' })]);
    });
    openAgent();
    fireEvent.click(await screen.findByRole('button', { name: /间歇跑/ }));
    expect(await screen.findByText('新会话记录')).toBeVisible();
    await act(async () => { release(history([message({ content: '不应显示的旧响应' })])); });
    expect(screen.queryByText('不应显示的旧响应')).not.toBeInTheDocument();
  });

  it('单轮入口仍可发送并展示原 Agent Verification 逐项信息', async () => {
    const requests = fakeApi((url) => url.pathname.endsWith('/chat')
      ? json({
        answer: '已核验睡前跑量', tool_calls: [], verification: {
          status: 'verified', items: [{ figure_id: 'f1', label: '跑步次数', status: 'verified', display: '2 次' }],
        },
      })
      : json({ items: [], next_cursor: null }));
    openAgent('/agent');
    fireEvent.click(screen.getByRole('button', { name: '单轮问答' }));
    fireEvent.click(await readyToAsk('这周跑了几次'));
    expect(await screen.findByText('跑步次数 · 2 次')).toBeVisible();
    expect(requests.filter(({ method }) => method === 'POST').map(({ url }) => url.pathname)).toEqual([`${BASE}/chat`]);
  });
});
