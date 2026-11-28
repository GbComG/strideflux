import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import ModelSetupWizard from '../ModelSetupWizard';

vi.mock('../../../api/settings', () => ({
  getLlmPresets: vi.fn(),
  updateModelSettings: vi.fn(),
  testModelConnection: vi.fn(),
}));

import {
  getLlmPresets,
  testModelConnection,
  updateModelSettings,
} from '../../../api/settings';

const presets = {
  presets: [
    {
      id: 'deepseek', label: 'DeepSeek', base_url: 'https://api.deepseek.com',
      models: ['deepseek-chat'], note: '官方 OpenAI 兼容接口', local: false,
      compatibility: 'openai_compatible_documented' as const,
    },
  ],
};

const okResult = {
  status: 'ok', error_type: null, message: '连接成功', latency_ms: 210,
  model: 'deepseek-chat', http_status: null,
};

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(getLlmPresets).mockResolvedValue(presets);
});

function fillForm(apiKey = 'sk-synthetic-wizard-0004') {
  fireEvent.change(screen.getByLabelText('模型服务地址（Base URL）'), { target: { value: 'https://api.deepseek.com' } });
  fireEvent.change(screen.getByLabelText('模型名称'), { target: { value: 'deepseek-chat' } });
  fireEvent.change(screen.getByLabelText('API Key'), { target: { value: apiKey } });
}

describe('ModelSetupWizard 首次模型配置', () => {
  it('展示供应商预设并可进入填写步骤', async () => {
    render(<ModelSetupWizard onDone={vi.fn()} onSkip={vi.fn()} />);
    expect(await screen.findByText('DeepSeek')).toBeInTheDocument();
    fireEvent.click(screen.getByText('DeepSeek'));
    await waitFor(() => expect(screen.getByLabelText('模型服务地址（Base URL）')).toHaveValue('https://api.deepseek.com'));
    expect(screen.getByLabelText('模型名称')).toHaveValue('deepseek-chat');
  });

  it('保存成功后自动测试连接并显示成功', async () => {
    vi.mocked(updateModelSettings).mockResolvedValue({
      preferences: {},
      llm: {
        base_url: 'https://api.deepseek.com', model: 'deepseek-chat', api_key_configured: true,
        temperature: null, max_tokens: null, root_key_configured: true, root_key_source: 'dpapi',
      },
    });
    vi.mocked(testModelConnection).mockResolvedValue(okResult);

    const onDone = vi.fn();
    render(<ModelSetupWizard onDone={onDone} onSkip={vi.fn()} />);
    fireEvent.click(await screen.findByText('DeepSeek'));
    await waitFor(() => expect(screen.getByLabelText('API Key')).toBeInTheDocument());
    fillForm();
    fireEvent.click(screen.getByRole('button', { name: '保存并测试连接' }));

    expect(await screen.findByText('配置成功 · 连接正常')).toBeInTheDocument();
    expect(updateModelSettings).toHaveBeenCalledWith({
      base_url: 'https://api.deepseek.com', model: 'deepseek-chat', api_key: 'sk-synthetic-wizard-0004',
    });
    expect(testModelConnection).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('button', { name: '开始使用' }));
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it('保存成功但连接失败时给出原因并允许改配置', async () => {
    vi.mocked(updateModelSettings).mockResolvedValue({
      preferences: {}, llm: {
        base_url: 'https://api.deepseek.com', model: 'deepseek-chat', api_key_configured: true,
        temperature: null, max_tokens: null, root_key_configured: true, root_key_source: 'dpapi',
      },
    });
    vi.mocked(testModelConnection).mockResolvedValue({
      status: 'auth_failed', error_type: 'LLM_UPSTREAM_ERROR',
      message: '认证失败：API Key 无效或已过期', latency_ms: 90, model: null, http_status: 401,
    });

    render(<ModelSetupWizard onDone={vi.fn()} onSkip={vi.fn()} />);
    fireEvent.click(await screen.findByText('DeepSeek'));
    await waitFor(() => expect(screen.getByLabelText('API Key')).toBeInTheDocument());
    fillForm();
    fireEvent.click(screen.getByRole('button', { name: '保存并测试连接' }));

    expect(await screen.findByText('已保存，但连接测试未通过')).toBeInTheDocument();
    expect(screen.getByText(/认证失败/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '修改配置' })).toBeInTheDocument();
  });

  it('保存失败时提示本机凭据问题，不进入结果页', async () => {
    vi.mocked(updateModelSettings).mockRejectedValue(new Error('500'));
    render(<ModelSetupWizard onDone={vi.fn()} onSkip={vi.fn()} />);
    fireEvent.click(await screen.findByText('DeepSeek'));
    await waitFor(() => expect(screen.getByLabelText('API Key')).toBeInTheDocument());
    fillForm();
    fireEvent.click(screen.getByRole('button', { name: '保存并测试连接' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('保存失败');
    expect(testModelConnection).not.toHaveBeenCalled();
  });

  it('跳过配置直接回调，不阻断本地功能', async () => {
    const onSkip = vi.fn();
    render(<ModelSetupWizard onDone={vi.fn()} onSkip={onSkip} />);
    fireEvent.click(await screen.findByRole('button', { name: '以后再说（先使用本地功能）' }));
    expect(onSkip).toHaveBeenCalledTimes(1);
  });
});
