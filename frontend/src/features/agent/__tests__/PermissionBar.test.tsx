import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import PermissionBar from '../PermissionBar';

const getAgentPermission = vi.fn();
const setAgentPermission = vi.fn();
const openAgentArtifact = vi.fn();

const pickAgentWorkspace = vi.fn();
vi.mock('../../../api/agentPermission', () => ({
  getAgentPermission: (...args: unknown[]) => getAgentPermission(...args),
  setAgentPermission: (...args: unknown[]) => setAgentPermission(...args),
  openAgentArtifact: (...args: unknown[]) => openAgentArtifact(...args),
  pickAgentWorkspace: (...args: unknown[]) => pickAgentWorkspace(...args),
}));

const MODES = [
  { mode: 'read_only', preset: 'strideflux-read', sandbox: 'read-only', approval: 'ask', label: '只读', description: '只读' },
  { mode: 'workspace_write', preset: 'strideflux-write', sandbox: 'workspace-write', approval: 'ask', label: '授权目录内写入', description: '目录内可写' },
  { mode: 'full_access', preset: 'strideflux-full', sandbox: 'danger-full-access', approval: 'never', label: '完全授权', description: '不围栏' },
];

function state(overrides: Record<string, unknown> = {}) {
  return {
    mode: 'read_only', preset: 'strideflux-read', sandbox: 'read-only', approval: 'ask',
    label: '只读', description: '只读', modes: MODES,
    workspace: 'E:/RunnerData/workspace', workspace_is_default: true,
    full_access_enabled: false,
    pending_approvals: [], restart_required: false, approval_channel: false,
    ...overrides,
  };
}

beforeEach(() => {
  getAgentPermission.mockReset();
  setAgentPermission.mockReset();
  pickAgentWorkspace.mockReset();
});

describe('PermissionBar', () => {
  it('展示原生沙箱名与授权目录，并说明下一个任务生效', async () => {
    getAgentPermission.mockResolvedValue(state());
    render(<PermissionBar />);
    expect(await screen.findByRole('button', { name: '只读' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('button', { name: '完全授权' })).toBeInTheDocument();
    expect(screen.getByText('read-only')).toBeInTheDocument();
    expect(screen.getByText(/E:\/RunnerData\/workspace/)).toBeInTheDocument();
    expect(screen.getByText(/下一个任务生效/)).toBeInTheDocument();
  });

  it('切换模式调用后端并采用返回的真实模式', async () => {
    getAgentPermission.mockResolvedValue(state());
    setAgentPermission.mockResolvedValue(state({
      mode: 'workspace_write', sandbox: 'workspace-write', label: '授权目录内写入',
      restart_required: true,
    }));
    render(<PermissionBar />);
    await screen.findByRole('button', { name: '授权目录内写入' });
    fireEvent.click(screen.getByRole('button', { name: '授权目录内写入' }));
    await waitFor(() => expect(setAgentPermission).toHaveBeenCalledWith('workspace_write'));
    expect(await screen.findByText('workspace-write')).toBeInTheDocument();
    expect(screen.getByText(/下一个任务生效/)).toBeInTheDocument();
  });

  it('没有审批通道时直说越界会被拒绝，而不是展示点不动的审批按钮', async () => {
    getAgentPermission.mockResolvedValue(state());
    render(<PermissionBar />);
    expect(await screen.findByText(/没有把审批送到界面的通道/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /允许/ })).toBeNull();
  });
});

describe('PermissionBar 授权目录', () => {
  it('可以改授权目录并保存，恢复默认时传空字符串', async () => {
    getAgentPermission.mockResolvedValue(state());
    setAgentPermission.mockResolvedValue(state({
      workspace: 'E:\训练资料', workspace_is_default: false,
    }));
    render(<PermissionBar />);
    await screen.findByText(/E:\/RunnerData\/workspace/);
    fireEvent.click(screen.getByRole('button', { name: '更改授权目录' }));
    const input = screen.getByLabelText('授权目录（绝对路径）');
    fireEvent.change(input, { target: { value: 'E:\训练资料' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));
    await waitFor(() => expect(setAgentPermission).toHaveBeenCalledWith('read_only', 'E:\训练资料'));
    expect(await screen.findByText(/E:\训练资料/)).toBeInTheDocument();
  });

  it('目录校验失败时显示后端错误，不假装保存成功', async () => {
    getAgentPermission.mockResolvedValue(state());
    setAgentPermission.mockRejectedValue(new Error('授权目录不存在'));
    render(<PermissionBar />);
    await screen.findByRole('button', { name: '更改授权目录' });
    fireEvent.click(screen.getByRole('button', { name: '更改授权目录' }));
    fireEvent.change(screen.getByLabelText('授权目录（绝对路径）'), { target: { value: 'D:\无此目录' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));
    await waitFor(() => expect(setAgentPermission).toHaveBeenCalled());
    // 保存失败时输入框仍在（没有误判成功）
    expect(screen.getByLabelText('授权目录（绝对路径）')).toBeInTheDocument();
  });
});

describe('PermissionBar 原生目录选择', () => {
  it('点浏览调用系统对话框并把结果填进输入框（不直接保存）', async () => {
    getAgentPermission.mockResolvedValue(state());
    pickAgentWorkspace.mockResolvedValue({ path: 'E:/训练资料/冬训' });
    render(<PermissionBar />);
    await screen.findByRole('button', { name: '更改授权目录' });
    fireEvent.click(screen.getByRole('button', { name: '更改授权目录' }));
    fireEvent.click(screen.getByRole('button', { name: '浏览…' }));
    const input = await screen.findByLabelText('授权目录（绝对路径）');
    await waitFor(() => expect(input).toHaveValue('E:/训练资料/冬训'));
    expect(setAgentPermission).not.toHaveBeenCalled();
  });

  it('无交互会话时明确报错并回退到手动输入', async () => {
    getAgentPermission.mockResolvedValue(state());
    pickAgentWorkspace.mockRejectedValue(new Error('当前环境无法弹出目录选择框'));
    render(<PermissionBar />);
    await screen.findByRole('button', { name: '更改授权目录' });
    fireEvent.click(screen.getByRole('button', { name: '更改授权目录' }));
    fireEvent.click(screen.getByRole('button', { name: '浏览…' }));
    await waitFor(() => expect(screen.getByLabelText('授权目录（绝对路径）')).toBeInTheDocument());
    expect(screen.queryByText(/无法弹出目录选择框/)).not.toBeNull();
  });
});
