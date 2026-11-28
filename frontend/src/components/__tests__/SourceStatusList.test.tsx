import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import SourceStatusList from '../SourceStatusList';
import { sourcesFixture } from '../../test/fixtures';

const baseProps = {
  sources: sourcesFixture,
  loading: false,
  error: null,
  timeZone: 'Asia/Tokyo',
  onRetry: () => {},
};

describe('SourceStatusList', () => {
  it('覆盖后端全部 8 种 DataSourceStatus', () => {
    render(<SourceStatusList {...baseProps} />);
    const labels = [
      '未配置',
      '已配置',
      '连接中',
      '已连接',
      '同步中',
      '同步失败',
      '需重新授权',
      '已停用',
    ];
    for (const label of labels) expect(screen.getByText(label)).toBeInTheDocument();
    expect(screen.getAllByText('最近同步：—')).toHaveLength(8);
  });

  it('按数据源状态启用两个厂商的同步，默认界面无接口说明', () => {
    render(<SourceStatusList {...baseProps} onSync={() => {}} />);
    const buttons = screen.getAllByRole('button', { name: '同步' });
    expect(buttons).toHaveLength(8);

    // fixture 偶数下标是 Garmin，奇数下标是 COROS。
    expect(buttons[0]).toBeDisabled();
    expect(buttons[1]).toBeEnabled();
    expect(buttons[7]).toBeDisabled(); // 已停用的 Garmin 源也不可同步
    expect(screen.queryByText(/PATCH \/ DELETE 仍为 501/)).not.toBeInTheDocument();
  });

  it('点击 Garmin 源只调用一次 onSync，不伪造成功文案', () => {
    const onSync = vi.fn();
    render(<SourceStatusList {...baseProps} onSync={onSync} />);

    fireEvent.click(screen.getAllByRole('button', { name: '同步' })[1]);

    expect(onSync).toHaveBeenCalledTimes(1);
    expect(onSync.mock.calls[0][0]).toMatchObject({ id: 2, source_type: 'garmin_mcp' });
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
  });

  it('同步中禁用按钮，完成后展示后端任务结果', () => {
    const { rerender } = render(
      <SourceStatusList
        {...baseProps}
        onSync={() => {}}
        syncStates={{ '2': { status: 'syncing' } }}
      />,
    );
    expect(screen.getByRole('button', { name: '处理同步请求…' })).toBeDisabled();

    rerender(
      <SourceStatusList
        {...baseProps}
        onSync={() => {}}
        syncStates={{ '2': { status: 'partial', jobId: 12, label: '任务 #12 部分完成：训练指标 failed' } }}
      />,
    );
    expect(screen.getByText('任务 #12 部分完成：训练指标 failed')).toBeInTheDocument();
  });

  it('失败展示真实错误而不是成功态', () => {
    render(
      <SourceStatusList
        {...baseProps}
        onSync={() => {}}
        syncStates={{ '2': { status: 'failed', label: 'CONFLICT · 当前数据源已有同步任务运行中' } }}
      />,
    );
    expect(screen.getByRole('alert')).toHaveTextContent('CONFLICT');
    expect(screen.queryByText(/任务 #/)).not.toBeInTheDocument();
  });
});
