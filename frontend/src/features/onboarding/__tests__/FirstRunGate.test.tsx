import { render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import FirstRunGate from '../FirstRunGate';
import { markModelSetupSkippedLocally, MODEL_SETUP_SKIPPED_KEY } from '../skipFlag';

vi.mock('../../../api/settings', () => ({ getSettings: vi.fn() }));

import { getSettings } from '../../../api/settings';

const baseLlm = {
  base_url: null, model: null, api_key_configured: false,
  temperature: null, max_tokens: null,
  root_key_configured: true, root_key_source: 'dpapi' as const,
};

function renderGate() {
  render(
    <MemoryRouter initialEntries={['/']}>
      <Routes>
        <Route
          path="/"
          element={<FirstRunGate><p>本地数据页</p></FirstRunGate>}
        />
        <Route path="/welcome" element={<p>初始化向导</p>} />
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  window.localStorage.clear();
});

describe('FirstRunGate 首次启动引导', () => {
  it('未配置模型且未跳过时引导到向导', async () => {
    vi.mocked(getSettings).mockResolvedValue({ preferences: {}, llm: baseLlm });
    renderGate();
    expect(await screen.findByText('初始化向导')).toBeInTheDocument();
  });

  it('已配置模型时保持原地，不打断本地功能', async () => {
    vi.mocked(getSettings).mockResolvedValue({
      preferences: {},
      llm: { ...baseLlm, api_key_configured: true, model: 'demo-model' },
    });
    renderGate();
    expect(await screen.findByText('本地数据页')).toBeInTheDocument();
    expect(screen.queryByText('初始化向导')).not.toBeInTheDocument();
  });

  it('本地已跳过时不重复引导', async () => {
    markModelSetupSkippedLocally();
    vi.mocked(getSettings).mockResolvedValue({ preferences: {}, llm: baseLlm });
    renderGate();
    expect(await screen.findByText('本地数据页')).toBeInTheDocument();
  });

  it('服务端偏好已记录跳过时同样不重复引导', async () => {
    vi.mocked(getSettings).mockResolvedValue({
      preferences: { model_setup_skipped: true },
      llm: baseLlm,
    });
    renderGate();
    await waitFor(() => expect(screen.getByText('本地数据页')).toBeInTheDocument());
    expect(window.localStorage.getItem(MODEL_SETUP_SKIPPED_KEY)).toBeNull();
  });

  it('读取状态失败时不阻断任何页面', async () => {
    vi.mocked(getSettings).mockRejectedValue(new Error('backend down'));
    renderGate();
    expect(await screen.findByText('本地数据页')).toBeInTheDocument();
  });
});
