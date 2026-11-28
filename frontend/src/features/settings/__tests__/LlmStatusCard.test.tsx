import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import LlmStatusCard from '../LlmStatusCard';
import { ApiError } from '../../../api/client';
import type { SettingsResponse } from '../../../api/types';

vi.mock('../../../api/settings', () => ({
  getSettings: vi.fn(),
  updateModelSettings: vi.fn(),
  deleteModelSettings: vi.fn(),
  testModelConnection: vi.fn(),
  getLlmPresets: vi.fn(),
}));

import {
  deleteModelSettings,
  getLlmPresets,
  getSettings,
  testModelConnection,
  updateModelSettings,
} from '../../../api/settings';

const configured: SettingsResponse = {
  preferences: { theme: 'dark' },
  llm: {
    base_url: 'https://api.example.com/v1',
    model: 'demo-model',
    api_key_configured: true,
    temperature: 0.7,
    max_tokens: 2048,
    root_key_configured: true,
    root_key_source: 'dpapi',
  },
};

const notConfigured: SettingsResponse = {
  preferences: {},
  llm: {
    base_url: null, model: null, api_key_configured: false,
    temperature: null, max_tokens: null,
    root_key_configured: true, root_key_source: 'environment',
  },
};

const presets = {
  presets: [
    {
      id: 'deepseek', label: 'DeepSeek', base_url: 'https://api.deepseek.com',
      models: ['deepseek-chat'], note: '官方 OpenAI 兼容接口', local: false,
      compatibility: 'openai_compatible_documented' as const,
    },
  ],
};

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(getLlmPresets).mockResolvedValue(presets);
});

describe('LlmStatusCard 模型连接状态', () => {
  it('已配置时展示密钥状态、模型与 Base URL，不出现明文密钥', async () => {
    vi.mocked(getSettings).mockResolvedValue(configured);
    render(<LlmStatusCard />);

    expect(await screen.findByText('已配置密钥')).toBeInTheDocument();
    expect(screen.getByText('模型 demo-model')).toBeInTheDocument();
    expect(screen.getByText('https://api.example.com/v1')).toBeInTheDocument();
    expect(screen.getByText(/0\.7 \/ 2048/)).toBeInTheDocument();
    expect(screen.getByText(/已保存 1 项界面偏好/)).toBeInTheDocument();
    expect(screen.getByText('未测试连接')).toBeInTheDocument();
  });

  it('未配置时走中性状态，字段缺失显示 —', async () => {
    vi.mocked(getSettings).mockResolvedValue(notConfigured);
    render(<LlmStatusCard />);

    expect(await screen.findByText('未配置密钥')).toBeInTheDocument();
    expect(screen.getByText('尚未选择模型')).toBeInTheDocument();
    expect(screen.getByText('—')).toBeInTheDocument();
  });

  it('本机凭据未初始化时给出明确提示，而不是让用户徒劳保存', async () => {
    vi.mocked(getSettings).mockResolvedValue({
      ...notConfigured,
      llm: { ...notConfigured.llm, root_key_configured: false, root_key_source: 'none' },
    });
    render(<LlmStatusCard />);
    expect(await screen.findByText(/本机凭据尚未初始化/)).toBeInTheDocument();
  });

  it('读取失败时展示错误与重试，重试重新请求', async () => {
    vi.mocked(getSettings)
      .mockRejectedValueOnce(
        new ApiError({ code: 'NETWORK_ERROR', message: '无法连接后端', network: true }),
      )
      .mockResolvedValue(notConfigured);
    render(<LlmStatusCard />);

    expect(await screen.findByRole('button', { name: '重试' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    await waitFor(() => expect(getSettings).toHaveBeenCalledTimes(2));
  });
});

it('saves the initial model through the existing contract and never renders the saved key', async () => {
  vi.mocked(getSettings).mockResolvedValueOnce(notConfigured).mockResolvedValue(configured);
  vi.mocked(updateModelSettings).mockResolvedValue(configured);
  render(<LlmStatusCard />);
  fireEvent.click(await screen.findByRole('button', { name: '配置模型' }));
  fireEvent.change(screen.getByLabelText('模型服务地址'), { target: { value: 'https://api.example.com/v1' } });
  fireEvent.change(screen.getByLabelText('模型名称'), { target: { value: 'demo-model' } });
  const key = screen.getByLabelText('模型服务密钥');
  expect(key).toHaveAttribute('type', 'password');
  fireEvent.change(key, { target: { value: 'synthetic-test-key' } });
  fireEvent.click(screen.getByRole('button', { name: '保存模型配置' }));
  expect(await screen.findByText('已配置密钥')).toBeInTheDocument();
  expect(updateModelSettings).toHaveBeenCalledWith({
    base_url: 'https://api.example.com/v1', model: 'demo-model', api_key: 'synthetic-test-key',
  });
  expect(screen.queryByDisplayValue('synthetic-test-key')).not.toBeInTheDocument();
});

it('选择供应商预设会填入地址与常用模型名', async () => {
  vi.mocked(getSettings).mockResolvedValue(notConfigured);
  render(<LlmStatusCard />);
  fireEvent.click(await screen.findByRole('button', { name: '配置模型' }));
  fireEvent.change(screen.getByLabelText('模型供应商'), { target: { value: 'deepseek' } });
  expect(screen.getByLabelText('模型服务地址')).toHaveValue('https://api.deepseek.com');
  expect(screen.getByLabelText('模型名称')).toHaveValue('deepseek-chat');
});

it('requires a separate key to change service address', async () => {
  vi.mocked(getSettings).mockResolvedValue(configured);
  render(<LlmStatusCard />);
  fireEvent.click(await screen.findByRole('button', { name: '编辑模型配置' }));
  fireEvent.change(screen.getByLabelText('模型服务地址'), { target: { value: 'https://other.example.com/v1' } });
  fireEvent.click(screen.getByRole('button', { name: '保存模型配置' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('更换服务地址');
  expect(updateModelSettings).not.toHaveBeenCalled();
});

it('测试连接展示成功结果，且不展示任何密钥', async () => {
  vi.mocked(getSettings).mockResolvedValue(configured);
  vi.mocked(testModelConnection).mockResolvedValue({
    status: 'ok', error_type: null, message: '连接成功', latency_ms: 120,
    model: 'demo-model', http_status: null,
  });
  render(<LlmStatusCard />);
  fireEvent.click(await screen.findByRole('button', { name: '测试连接' }));
  expect(await screen.findByText(/连接成功（120 ms/)).toBeInTheDocument();
  expect(screen.getByText('连接正常')).toBeInTheDocument();
  expect(screen.queryByDisplayValue('sk-')).not.toBeInTheDocument();
});

it('测试连接失败时展示后端给出的错误类型文案', async () => {
  vi.mocked(getSettings).mockResolvedValue(configured);
  vi.mocked(testModelConnection).mockResolvedValue({
    status: 'auth_failed', error_type: 'LLM_UPSTREAM_ERROR', message: '认证失败：API Key 无效或已过期',
    latency_ms: 88, model: null, http_status: 401,
  });
  render(<LlmStatusCard />);
  fireEvent.click(await screen.findByRole('button', { name: '测试连接' }));
  expect(await screen.findByText(/认证失败/)).toBeInTheDocument();
  expect(screen.getByText('连接异常')).toBeInTheDocument();
});

it('删除配置必须二次确认后才调用后端', async () => {
  vi.mocked(getSettings).mockResolvedValue(configured);
  vi.mocked(deleteModelSettings).mockResolvedValue(notConfigured);
  render(<LlmStatusCard />);

  fireEvent.click(await screen.findByRole('button', { name: '删除配置' }));
  expect(deleteModelSettings).not.toHaveBeenCalled();
  expect(screen.getByRole('alertdialog')).toHaveTextContent('确认删除');

  fireEvent.click(screen.getByRole('button', { name: '确认删除' }));
  await waitFor(() => expect(deleteModelSettings).toHaveBeenCalledTimes(1));
});
