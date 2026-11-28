import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ToastProvider, useToast } from '../../components/Toast';
import { resetLocaleForTests, setLocale } from '../../i18n';

function PushButton({ messageKey, summary }: { messageKey: 'settingsPage.backendConnected' | 'settingsPage.backendNotConnected'; summary?: string }) {
  const { push } = useToast();
  return (
    <button type="button" onClick={() => push(messageKey, 'success', { summary })}>
      push
    </button>
  );
}

describe('Toast 语言状态', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    resetLocaleForTests();
  });

  afterEach(() => {
    resetLocaleForTests();
    vi.useRealTimers();
  });

  it('中文提示在切换英文后立即显示英文，状态和参数保留', async () => {
    render(
      <ToastProvider>
        <PushButton messageKey="settingsPage.backendConnected" summary="status=ok" />
      </ToastProvider>,
    );
    fireEvent.click(screen.getByRole('button', { name: 'push' }));
    expect(screen.getByTestId('toast')).toHaveTextContent('后端已连接：status=ok');

    await act(async () => setLocale('en-US'));
    expect(screen.getByTestId('toast')).toHaveTextContent('Backend connected: status=ok');
    expect(screen.getByTestId('toast')).toHaveAttribute('data-variant', 'success');
  });

  it('英文提示在切换中文后立即显示中文，不产生重复 Toast', async () => {
    setLocale('en-US');
    render(
      <ToastProvider>
        <PushButton messageKey="settingsPage.backendNotConnected" summary="HTTP 503" />
      </ToastProvider>,
    );
    fireEvent.click(screen.getByRole('button', { name: 'push' }));
    expect(screen.getByTestId('toast')).toHaveTextContent('Backend not connected: HTTP 503');

    await act(async () => setLocale('zh-CN'));
    expect(screen.getAllByTestId('toast')).toHaveLength(1);
    expect(screen.getByTestId('toast')).toHaveTextContent('后端未连接：HTTP 503');
  });
});
