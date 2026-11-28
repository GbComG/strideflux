import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import AgentToolList from '../AgentToolList';
import { ApiError } from '../../../api/client';
import type { AgentTool } from '../../../api/agent';

vi.mock('../../../api/agent', () => ({
  listAgentTools: vi.fn(),
}));

import { listAgentTools } from '../../../api/agent';

const tools: AgentTool[] = [
  {
    name: 'activities_query',
    description: '按时间范围/类型查询当前用户的训练记录（只读，返回分页列表）',
    parameters: { type: 'object', properties: { start: { type: 'string' } }, required: ['start'] },
    permission_scope: 'user:read',
    timeout_s: 15,
    max_items: 50,
  },
  {
    name: 'stats_compute',
    description: '对当前用户的跑步活动计算可复算统计摘要（只读；summary/volume）',
    parameters: { type: 'object' },
    permission_scope: 'user:read',
    timeout_s: 15,
    max_items: 500,
  },
];

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(listAgentTools).mockResolvedValue({ items: tools, total: 2 });
});

describe('AgentToolList 已注册工具只读清单', () => {
  it('渲染后端返回的工具名、描述与权限范围', async () => {
    render(<AgentToolList />);
    expect(await screen.findByText('activities_query')).toBeInTheDocument();
    expect(screen.getByText('stats_compute')).toBeInTheDocument();
    expect(screen.getByText(/可复算统计摘要/)).toBeInTheDocument();
    expect(screen.getAllByText('user:read')).toHaveLength(2);
    expect(screen.getByText(/最多返回 500 条/)).toBeInTheDocument();
  });

  it('读取失败时展示错误与重试，重试重新请求工具清单', async () => {
    vi.mocked(listAgentTools).mockRejectedValueOnce(
      new ApiError({ code: 'NETWORK_ERROR', message: '无法连接后端', network: true }),
    );
    render(<AgentToolList />);

    expect(await screen.findByRole('button', { name: '重试' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '重试' }));

    await waitFor(() => {
      expect(listAgentTools).toHaveBeenCalledTimes(2);
    });
  });

  it('后端返回空清单时走空态，不生成示例工具', async () => {
    vi.mocked(listAgentTools).mockResolvedValue({ items: [], total: 0 });
    render(<AgentToolList />);
    expect(await screen.findByText('暂无已注册工具')).toBeInTheDocument();
  });
});
