import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '../../../api/client';
import type { AgentChatResponse } from '../../../api/agent';
import AgentChat from '../AgentChat';

vi.mock('../../../api/agent', () => ({
  sendAgentMessage: vi.fn(),
}));

import { sendAgentMessage } from '../../../api/agent';

const mockedSend = vi.mocked(sendAgentMessage);

function response(overrides: Partial<AgentChatResponse> = {}): AgentChatResponse {
  return {
    answer: '近 30 天共 34 次跑步，合计 **175.11** km。',
    tool_calls: [
      {
        name: 'stats_compute',
        arguments: { metric: 'summary', range: '30d' },
        ok: true,
        status: 'ok',
        duration_ms: 12,
        error_code: null,
        error_message: null,
      },
    ],
    model: 'deepseek-chat',
    rounds: 2,
    truncated_tool_calls: 0,
    tool_call_limit: 2,
    data_source: 'database',
    persisted: false,
    generated_at: '2026-11-20T06:00:00Z',
    ...overrides,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe('AgentChat 对话区', () => {
  it('空态展示示例问题，不预置伪造回答', () => {
    render(<AgentChat />);
    expect(screen.getByText('问你自己的训练数据')).toBeInTheDocument();
    expect(screen.getByText(/后端核验/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '我最近30天跑了多少公里？' })).toBeInTheDocument();
    expect(screen.queryByText(/km。/)).not.toBeInTheDocument();
  });

  it('发送后展示加载态、真实回答与工具调用摘要', async () => {
    let resolve: (value: AgentChatResponse) => void = () => {};
    mockedSend.mockImplementation(
      () =>
        new Promise<AgentChatResponse>((resolvePromise) => {
          resolve = resolvePromise;
        }),
    );

    render(<AgentChat />);
    fireEvent.change(screen.getByLabelText('输入训练数据问题'), {
      target: { value: '我最近30天跑了多少公里？' },
    });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));

    expect(await screen.findByText('正在查询真实训练数据…')).toBeInTheDocument();
    expect(screen.getByText('我最近30天跑了多少公里？')).toBeInTheDocument();

    await act(async () => {
      resolve(response());
    });

    expect(await screen.findByText(/175\.11/)).toBeInTheDocument();
    expect(screen.queryByText('正在查询真实训练数据…')).not.toBeInTheDocument();
    expect(screen.getByText('stats_compute')).toBeInTheDocument();
    expect(screen.getByText('12ms')).toBeInTheDocument();
    expect(screen.getByText(/模型 deepseek-chat/)).toBeInTheDocument();
    expect(mockedSend).toHaveBeenCalledWith('我最近30天跑了多少公里？', expect.anything());
  });

  it('后端错误按 code/message 展示，并支持重新发送', async () => {
    mockedSend.mockRejectedValueOnce(
      new ApiError({
        code: 'LLM_NOT_CONFIGURED',
        message: '尚未配置可用的模型服务',
        http_status: 409,
      }),
    );
    render(<AgentChat />);
    fireEvent.change(screen.getByLabelText('输入训练数据问题'), {
      target: { value: '帮我总结最近的训练情况。' },
    });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('LLM_NOT_CONFIGURED');
    expect(screen.getByText(/尚未配置可用的模型服务/)).toBeInTheDocument();
    expect(screen.getByText(/请先在系统设置写入模型/)).toBeInTheDocument();

    mockedSend.mockResolvedValueOnce(response({ answer: '重试成功。', tool_calls: [] }));
    fireEvent.click(screen.getByRole('button', { name: '重新发送' }));
    expect(await screen.findByText('重试成功。')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument());
  });

  it('Enter 发送，Shift+Enter 不发送', async () => {
    mockedSend.mockResolvedValue(response({ answer: '已收到。', tool_calls: [] }));
    render(<AgentChat />);
    const textarea = screen.getByLabelText('输入训练数据问题');

    fireEvent.change(textarea, { target: { value: '最近一次训练怎么样？' } });
    fireEvent.keyDown(textarea, { key: 'Enter', shiftKey: true });
    expect(mockedSend).not.toHaveBeenCalled();

    fireEvent.keyDown(textarea, { key: 'Enter', shiftKey: false });
    expect(await screen.findByText('已收到。')).toBeInTheDocument();
    expect(mockedSend).toHaveBeenCalledWith('最近一次训练怎么样？', expect.anything());
  });

  it('展示后端数值核验状态并标注未通过项', async () => {
    mockedSend.mockResolvedValueOnce(
      response({
        answer: '共 2 次跑步，合计 （该数值未通过核验）。',
        tool_calls: [],
        verification: {
          status: 'partial',
          figures_total: 2,
          figures_verified: 1,
          figures_unverified: 1,
          message: '部分数值未通过核验，已在回答中明确标注',
          items: [
            {
              figure_id: 'f_count',
              label: '跑步次数',
              status: 'verified',
              reason: null,
              display: '2 次',
            },
            {
              figure_id: 'f_distance',
              label: '总距离',
              status: 'unverified',
              reason: '声明的 value 与工具结果不一致或精度不符合规则',
              display: null,
            },
          ],
        },
      }),
    );
    render(<AgentChat />);
    fireEvent.change(screen.getByLabelText('输入训练数据问题'), {
      target: { value: '最近几天跑了多少？' },
    });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));

    expect(await screen.findByText('部分数值未通过核验')).toBeInTheDocument();
    expect(screen.getByText('跑步次数 · 2 次')).toBeInTheDocument();
    expect(screen.getByText('总距离 · 未通过核验')).toBeInTheDocument();
  });

  it('工具失败时显示失败状态与错误码', async () => {
    mockedSend.mockResolvedValue(
      response({
        answer: '当前只支持只读查询。',
        tool_calls: [
          {
            name: 'delete_activity',
            arguments: {},
            ok: false,
            status: 'rejected',
            duration_ms: 0,
            error_code: 'NOT_FOUND',
            error_message: '工具未注册',
          },
        ],
      }),
    );
    render(<AgentChat />);
    fireEvent.change(screen.getByLabelText('输入训练数据问题'), {
      target: { value: '删掉第一条记录' },
    });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));

    expect(await screen.findByText('当前只支持只读查询。')).toBeInTheDocument();
    expect(screen.getByText('NOT_FOUND')).toBeInTheDocument();
  });
});
