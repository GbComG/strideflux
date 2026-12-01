import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import AgentWorkspace from '../AgentWorkspace';

const listConversations = vi.fn();
const createConversation = vi.fn();
const renameConversation = vi.fn();
const deleteConversation = vi.fn();
const listTools = vi.fn();
const listSources = vi.fn();
const getAssets = vi.fn();
const getPlan = vi.fn();
const getBudget = vi.fn();
const startRun = vi.fn();
const watchRun = vi.fn();
const listRuns = vi.fn();

vi.mock('../../../api/agent', () => ({
  listAgentConversations: (...args: unknown[]) => listConversations(...args),
  createAgentConversation: (...args: unknown[]) => createConversation(...args),
  renameAgentConversation: (...args: unknown[]) => renameConversation(...args),
  deleteAgentConversation: (...args: unknown[]) => deleteConversation(...args),
  listAgentTools: (...args: unknown[]) => listTools(...args),
  getAgentBudget: (...args: unknown[]) => getBudget(...args),
}));
vi.mock('../../../api/sources', () => ({ listSources: (...args: unknown[]) => listSources(...args) }));
vi.mock('../../../api/agentPermission', () => ({
  getAgentPermission: () => Promise.resolve({
    mode: 'read_only', preset: 'strideflux-read', sandbox: 'read-only', approval: 'ask',
    label: '只读', description: '只读', workspace: 'E:/ws', workspace_is_default: true,
    pending_approvals: [], restart_required: false, approval_channel: false,
    modes: [{ mode: 'read_only', preset: 'strideflux-read', sandbox: 'read-only', approval: 'ask', label: '只读', description: '只读' }],
  }),
  setAgentPermission: () => Promise.resolve({}),
  openAgentArtifact: () => Promise.resolve({}),
}));
vi.mock('../../../api/trainingAssets', () => ({
  getTrainingAssets: (...args: unknown[]) => getAssets(...args),
  getTrainingPlan: (...args: unknown[]) => getPlan(...args),
}));
vi.mock('../../../api/agentRuns', () => ({
  startAgentRun: (...args: unknown[]) => startRun(...args),
  watchAgentRun: (...args: unknown[]) => watchRun(...args),
  listAgentRuns: (...args: unknown[]) => listRuns(...args),
  getAgentRun: vi.fn(),
}));
vi.mock('../TrainingMemoryCard', () => ({ default: () => <div>记忆卡</div> }));

const conversation = (id: number, title: string | null = null) => ({
  id, title, created_at: '2026-11-29T10:00:00Z', updated_at: '2026-11-29T10:00:00Z', busy: false,
});

beforeEach(() => {
  vi.clearAllMocks();
  listConversations.mockResolvedValue({ items: [conversation(1)], next_cursor: null });
  createConversation.mockResolvedValue(conversation(2, null));
  renameConversation.mockResolvedValue(conversation(1, '晨跑复盘'));
  deleteConversation.mockResolvedValue(undefined);
  listTools.mockResolvedValue({ items: [{ name: 'training_load', description: '负荷', permission_scope: 'user:read', timeout_s: 10, max_items: 10, parameters: { type: 'object' } }], total: 1 });
  listSources.mockResolvedValue({ items: [{ id: 1, name: 'Garmin', source_type: 'garmin_mcp', status: 'connected' }], total: 1 });
  getAssets.mockResolvedValue({ root: 'x', plans: [{ plan_id: 'p1', latest: 1, versions: 1 }], logs: [], reviews: { weekly: [], monthly: [], cycle: [] }, body_metrics: false });
  getPlan.mockResolvedValue({ plan_id: 'p1', version: 1, confirmed_by_user: false, reason: '草案', weeks: [{ sessions: [{ day: 'tue', kind: 'quality', distance_km: 8 }] }] });
  getBudget.mockResolvedValue({ day_used: '0.01', day_limit: '10', day_reserved: '0', month_used: '0.2', month_limit: '100', month_reserved: '0', currency: 'CNY', recent_requests: 3 });
  listRuns.mockResolvedValue([]);
  startRun.mockResolvedValue({ run_id: 'r1', session_id: 'conv-1', status: 'running', finish_reason: null, final_text: '', error: null, events: [] });
  watchRun.mockResolvedValue(undefined);
});

describe('AgentWorkspace', () => {
  it('渲染三栏并加载会话、工具、MCP、预算真实数据', async () => {
    render(<AgentWorkspace />);
    expect(screen.getByLabelText('会话')).toBeTruthy();
    expect(screen.getByLabelText('上下文')).toBeTruthy();
    await waitFor(() => expect(screen.getByText('会话 1')).toBeTruthy());

    fireEvent.click(screen.getByRole('button', { name: '工具' }));
    await waitFor(() => expect(screen.getByText('training_load')).toBeTruthy());

    fireEvent.click(screen.getByRole('button', { name: 'MCP' }));
    await waitFor(() => expect(screen.getByText('Garmin')).toBeTruthy());

    fireEvent.click(screen.getByRole('button', { name: '预算' }));
    await waitFor(() => expect(screen.getByText(/0\.01 \/ 10/)).toBeTruthy());
  });

  it('新建、重命名、删除会话都会调用真实接口', async () => {
    render(<AgentWorkspace />);
    await waitFor(() => expect(screen.getByText('会话 1')).toBeTruthy());

    fireEvent.click(screen.getAllByRole('button', { name: '重命名' })[0]);
    const input = screen.getByLabelText('会话标题');
    fireEvent.change(input, { target: { value: '晨跑复盘' } });
    await act(async () => { fireEvent.keyDown(input, { key: 'Enter' }); });
    expect(renameConversation).toHaveBeenCalledWith(1, '晨跑复盘');

    await act(async () => { fireEvent.click(screen.getAllByRole('button', { name: '删除' })[0]); });
    expect(deleteConversation).toHaveBeenCalledWith(1);

    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '新建会话' })); });
    expect(createConversation).toHaveBeenCalled();
  });

  it('计划标签读取真实计划资产并展示周次', async () => {
    render(<AgentWorkspace />);
    fireEvent.click(screen.getByRole('button', { name: '计划' }));
    await waitFor(() => expect(screen.getByText('p1 · v1')).toBeTruthy());
    expect(screen.getByText('草稿')).toBeTruthy();
    // 计划标签现在是月历：草稿计划没有生效日，会明确标注锚点，并按天显示安排。
    expect(screen.getByText(/计划尚未确认生效/)).toBeTruthy();
    // 草稿计划锚定到本周周一；周二的课可能落在下个月，翻页后再断言。
    if (!screen.queryAllByText(/8km/).length) {
      await act(async () => { fireEvent.click(screen.getByRole('button', { name: '下个月' })); });
    }
    expect(screen.getAllByText(/8km/).length).toBeGreaterThan(0);
  });

  it('提交任务时把会话 id 传给后端并显示执行状态', async () => {
    render(<AgentWorkspace />);
    await waitFor(() => expect(screen.getByText('会话 1')).toBeTruthy());
    fireEvent.click(screen.getByText('会话 1'));

    fireEvent.change(screen.getByLabelText('告诉 Agent 你想分析什么'), { target: { value: '总结本周训练' } });
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '开始分析' })); });

    await waitFor(() => expect(startRun).toHaveBeenCalledWith('总结本周训练', expect.objectContaining({ conversationId: 1 })));
  });
});
