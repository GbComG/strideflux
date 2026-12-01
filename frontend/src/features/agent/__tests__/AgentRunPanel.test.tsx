import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../../api/client';
import AgentRunPanel from '../AgentRunPanel';

const startAgentRun = vi.fn();
const watchAgentRun = vi.fn();
const listAgentRuns = vi.fn();
const getAgentRun = vi.fn();

const decideAgentApproval = vi.fn();
const openAgentArtifact = vi.fn();
vi.mock('../../../api/agentPermission', () => ({
  decideAgentApproval: (...args: unknown[]) => decideAgentApproval(...args),
  openAgentArtifact: (...args: unknown[]) => openAgentArtifact(...args),
}));

vi.mock('../../../api/agentRuns', () => ({
  startAgentRun: (...args: unknown[]) => startAgentRun(...args),
  watchAgentRun: (...args: unknown[]) => watchAgentRun(...args),
  listAgentRuns: (...args: unknown[]) => listAgentRuns(...args),
  getAgentRun: (...args: unknown[]) => getAgentRun(...args),
}));

function run(overrides: Record<string, unknown> = {}) {
  return {
    run_id: 'r1', session_id: 's1', status: 'running',
    finish_reason: null, final_text: '', error: null, events: [], ...overrides,
  };
}

beforeEach(() => {
  decideAgentApproval.mockReset();
  openAgentArtifact.mockReset();
  decideAgentApproval.mockResolvedValue({});
  startAgentRun.mockReset();
  watchAgentRun.mockReset();
  listAgentRuns.mockReset();
  getAgentRun.mockReset();
  listAgentRuns.mockResolvedValue([]);
});

describe('AgentRunPanel', () => {
  it('提交后按真实事件渲染时间线、工具卡与最终回答', async () => {
    startAgentRun.mockResolvedValue(run({
      events: [{ type: 'run_started' }],
    }));
    watchAgentRun.mockImplementation(async (_id: string, onEvent: (e: unknown) => void) => {
      onEvent({ type: 'plan_updated', step: 1 });
      onEvent({ type: 'tool_call_started', tool: 'mcp__strideflux__training_load', arguments: '{"range":"7d"}' });
      onEvent({ type: 'tool_call_completed', ok: true, summary: '{"ok": true, "data": {"weekly": 43.34}}' });
      onEvent({ type: 'answer', text: '本周 43.34 km，平均 4:51/km。' });
      onEvent({ type: 'run_completed', finish_reason: 'completed' });
    });

    render(<AgentRunPanel />);
    fireEvent.change(screen.getByLabelText('告诉 Agent 你想分析什么'), {
      target: { value: '总结这周训练' },
    });
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: '开始分析' }));
    });

    await waitFor(() => expect(screen.getByText(/本周 43\.34 km/)).toBeTruthy());
    expect(screen.getByText('正在调用工具')).toBeTruthy();
    expect(screen.getByText('training_load')).toBeTruthy();
    expect(screen.getByText('工具调用完成')).toBeTruthy();
    expect(screen.getByText('第 1 步')).toBeTruthy();
    expect(startAgentRun).toHaveBeenCalledWith('总结这周训练', expect.anything());
  });

  it('工具失败与运行失败如实展示，不粉饰成功', async () => {
    startAgentRun.mockResolvedValue(run());
    watchAgentRun.mockImplementation(async (_id: string, onEvent: (e: unknown) => void) => {
      onEvent({ type: 'tool_call_failed', ok: false, summary: '{"ok": false, "error_code": "TOOL_TIMEOUT"}' });
      onEvent({ type: 'run_failed', message: '预算不足' });
    });

    render(<AgentRunPanel />);
    fireEvent.change(screen.getByLabelText('告诉 Agent 你想分析什么'), { target: { value: 'x' } });
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: '开始分析' }));
    });

    await waitFor(() => expect(screen.getByText('工具调用失败')).toBeTruthy());
    expect(screen.getByText(/任务失败/)).toBeTruthy();
  });

  it('提交失败时展示后端错误码', async () => {
    startAgentRun.mockRejectedValue(new ApiError({ code: 'VALIDATION_ERROR', message: '模型未配置' }));

    render(<AgentRunPanel />);
    fireEvent.change(screen.getByLabelText('告诉 Agent 你想分析什么'), { target: { value: 'x' } });
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: '开始分析' }));
    });

    await waitFor(() => expect(screen.getByRole('alert')).toBeTruthy());
    expect(screen.getByRole('alert').textContent).toContain('VALIDATION_ERROR');
  });

  it('刷新后可从历史记录恢复已落盘的任务', async () => {
    listAgentRuns.mockResolvedValue([
      { run_id: 'old-1', session_id: 's', status: 'completed', finish_reason: 'completed', final_text: '上次的结论', error: null, events: [] },
    ]);
    getAgentRun.mockResolvedValue({
      run_id: 'old-1', session_id: 's', status: 'completed', finish_reason: 'completed',
      final_text: '上次的结论', error: null,
      events: [
        { type: 'tool_call_started', tool: 'mcp__strideflux__training_load' },
        { type: 'answer', text: '上周 43.34 km' },
      ],
    });

    render(<AgentRunPanel />);
    fireEvent.click(await screen.findByText(/最近任务/));
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /completed/ }));
    });

    await waitFor(() => expect(screen.getByText(/上周 43\.34 km/)).toBeTruthy());
    expect(getAgentRun).toHaveBeenCalledWith('old-1');
  });
});

describe('AgentRunPanel 文件产物', () => {
  it('只把工具回传了绝对路径的写入显示成产物卡', async () => {
    startAgentRun.mockResolvedValue(run({ events: [] }));
    watchAgentRun.mockImplementation(async (_id: string, onEvent: (e: unknown) => void) => {
      onEvent({
        type: 'tool_call_completed', ok: true, tool: 'mcp__strideflux__write',
        summary: 'Updated file E:\\RunnerData\\workspace\\本周复盘.md',
      });
      onEvent({ type: 'answer', text: '已写入本周复盘。' });
      onEvent({ type: 'run_completed', finish_reason: 'completed' });
    });
    render(<AgentRunPanel />);
    fireEvent.change(screen.getByLabelText('告诉 Agent 你想分析什么'), { target: { value: '写一份复盘' } });
    fireEvent.click(screen.getByRole('button', { name: '开始分析' }));
    expect(await screen.findByText('文件产物')).toBeInTheDocument();
    expect(screen.getByText('E:\\RunnerData\\workspace\\本周复盘.md')).toBeInTheDocument();
  });

  it('纯文本回答不会被伪装成文件产物', async () => {
    startAgentRun.mockResolvedValue(run({ events: [] }));
    watchAgentRun.mockImplementation(async (_id: string, onEvent: (e: unknown) => void) => {
      onEvent({ type: 'tool_call_completed', ok: true, tool: 'mcp__strideflux__training_load', summary: '{"ok": true}' });
      onEvent({ type: 'answer', text: '本周跑量 43.34 km。' });
      onEvent({ type: 'run_completed', finish_reason: 'completed' });
    });
    render(<AgentRunPanel />);
    fireEvent.change(screen.getByLabelText('告诉 Agent 你想分析什么'), { target: { value: '本周跑量' } });
    fireEvent.click(screen.getByRole('button', { name: '开始分析' }));
    await screen.findByText('本周跑量 43.34 km。');
    expect(screen.queryByText('文件产物')).toBeNull();
  });
});

describe('AgentRunPanel 审批卡', () => {
  it('真实 approval_required 事件渲染审批卡，点"允许本次"提交 allow', async () => {
    startAgentRun.mockResolvedValue(run({ events: [] }));
    watchAgentRun.mockImplementation(async (_id: string, onEvent: (e: unknown) => void) => {
      onEvent({
        type: 'approval_required', request_id: 'req-1', tool: 'write',
        reason: 'escalate sandbox to danger-full-access: 目标文件在工作区之外',
      });
    });
    render(<AgentRunPanel />);
    fireEvent.change(screen.getByLabelText('告诉 Agent 你想分析什么'), { target: { value: '写个文件' } });
    fireEvent.click(screen.getByRole('button', { name: '开始分析' }));
    expect(await screen.findByText('需要你确认的操作')).toBeInTheDocument();
    expect(screen.getByText('工具：write')).toBeInTheDocument();
    expect(screen.getByText(/escalate sandbox to danger-full-access/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '允许本次' }));
    await waitFor(() => expect(decideAgentApproval).toHaveBeenCalledWith('r1', 'req-1', 'allow'));
    await waitFor(() => expect(screen.queryByText('需要你确认的操作')).toBeNull());
  });

  it('approval_settled 之后卡片消失，不残留过期审批', async () => {
    startAgentRun.mockResolvedValue(run({ events: [] }));
    watchAgentRun.mockImplementation(async (_id: string, onEvent: (e: unknown) => void) => {
      onEvent({ type: 'approval_required', request_id: 'req-2', tool: 'write' });
      onEvent({ type: 'approval_settled', request_id: 'req-2', outcome: 'rejected' });
    });
    render(<AgentRunPanel />);
    fireEvent.change(screen.getByLabelText('告诉 Agent 你想分析什么'), { target: { value: '写个文件' } });
    fireEvent.click(screen.getByRole('button', { name: '开始分析' }));
    await waitFor(() => expect(screen.queryByText('需要你确认的操作')).toBeNull());
  });
});
