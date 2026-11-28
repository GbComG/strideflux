import { act, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import ActivityStreamCard from '../ActivityStreamCard';
import { resetLocaleForTests, setLocale } from '../../../i18n';

vi.mock('../../../charts/EChart', () => ({
  default: ({ option }: { option?: { series?: Array<{ name?: string }> } }) => (
    <div data-testid="stream-chart" data-series={option?.series?.[0]?.name ?? ''} />
  ),
}));

const data = {
  activity_id: 7,
  stream_type: 'hr',
  sampled: true,
  original_points: 3,
  points: [
    { t: 0, v: 120 },
    { t: 60, v: 150 },
  ],
};

function renderCard() {
  return render(
    <ActivityStreamCard
      kind="hr"
      title="心率曲线"
      description="逐点心率"
      data={data}
      loading={false}
      error={null}
      onRetry={() => undefined}
    />,
  );
}

describe('ActivityStreamCard 语言缓存', () => {
  beforeEach(() => resetLocaleForTests());
  afterEach(() => resetLocaleForTests());

  it('切换语言后图表系列名重建，不保留旧语言', async () => {
    renderCard();
    expect(screen.getByTestId('stream-chart')).toHaveAttribute('data-series', '心率');

    await act(async () => setLocale('en-US'));
    expect(screen.getByTestId('stream-chart')).toHaveAttribute('data-series', 'Heart rate');
  });

  it('切回中文后同样更新', async () => {
    setLocale('en-US');
    renderCard();
    expect(screen.getByTestId('stream-chart')).toHaveAttribute('data-series', 'Heart rate');

    await act(async () => setLocale('zh-CN'));
    expect(screen.getByTestId('stream-chart')).toHaveAttribute('data-series', '心率');
  });
});
