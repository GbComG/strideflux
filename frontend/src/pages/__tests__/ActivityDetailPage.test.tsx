import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import ActivityDetailPage from '../ActivityDetailPage';
import type { ActivityDetail } from '../../api/types';
import { resetLocaleForTests, setLocale } from '../../i18n';

vi.mock('../../api/activities', () => ({
  getActivity: vi.fn(),
  patchActivity: vi.fn(),
  deleteActivity: vi.fn(),
  getActivityLaps: vi.fn(),
  getActivityStreams: vi.fn(),
}));

vi.mock('../../charts/TrackMap', () => ({
  default: ({ points }: { points: Array<{ lat?: number | null }> }) => (
    <div data-testid="track-map" data-points={points.length} />
  ),
}));

vi.mock('../../charts/EChart', () => ({
  default: ({ ariaLabel }: { ariaLabel?: string }) => (
    <div data-testid="stream-chart" aria-label={ariaLabel} />
  ),
}));

vi.mock('../../hooks/useUserTimeZone', () => ({
  useUserTimeZone: () => ({
    status: 'ready',
    timeZone: 'Asia/Tokyo',
    fallback: false,
    error: null,
  }),
}));

import { deleteActivity, getActivity, getActivityLaps, getActivityStreams, patchActivity } from '../../api/activities';

const detail: ActivityDetail = {
  id: 7,
  activity_type: 'running',
  started_at: '2026-11-18T22:30:00Z',
  duration_s: 1800,
  moving_duration_s: null,
  distance_m: 5000,
  avg_pace_s_per_km: 360,
  best_pace_s_per_km: null,
  avg_hr: 148,
  max_hr: null,
  elevation_gain_m: null,
  title: '晨跑 5K',
  source_count: 1,
  sources: ['manual'],
  is_simulated: false,
  is_manual_edited: false,
  calories: null,
  elevation_loss_m: null,
  note: null,
  available_fields: ['avg_hr'],
  missing_fields: ['max_hr'],
  hr_zones: [],
};

function renderPage() {
  return render(
    <MemoryRouter initialEntries={['/activities/7']}>
      <Routes>
        <Route path="/activities/:id" element={<ActivityDetailPage />} />
        <Route path="/activities" element={<div>活动列表页</div>} />
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  resetLocaleForTests();
  vi.clearAllMocks();
  vi.mocked(getActivity).mockResolvedValue(detail);
  vi.mocked(getActivityLaps).mockResolvedValue({ items: [] });
  vi.mocked(patchActivity).mockResolvedValue({ ...detail, ...{} } as never);
  vi.mocked(deleteActivity).mockResolvedValue(undefined);
  vi.mocked(getActivityStreams).mockImplementation((_id, params) =>
    Promise.resolve({
      activity_id: 7,
      stream_type: params?.type ?? 'gps',
      sampled: true,
      original_points: 0,
      points: [],
    }),
  );
});

describe('ActivityDetailPage 编辑与删除', () => {
  it('通过活动 API 显示 COROS 指标并切换三套圈组', async () => {
    vi.mocked(getActivity).mockResolvedValue({
      ...detail,
      sources: ['coros_mcp'],
      avg_power_w: 275,
      training_load: 83,
      training_load_source: 'coros_mcp',
      aerobic_te: 2.1,
      anaerobic_te: 2.9,
      avg_stride_m: null,
      training_focus: 'Threshold',
      performance: 'Productive',
    });
    const lap = {
      lap_index: 1,
      distance_m: 4000.3,
      duration_s: 866.56,
      avg_pace_s_per_km: 216.62,
      avg_hr: 169,
      max_hr: 177,
    };
    const group = (distance_m: number, lap_count: number) => ({
      distance_m,
      lap_count,
      items: Array.from({ length: lap_count }, (_, index) => ({ ...lap, distance_m, lap_index: index + 1 })),
    });
    vi.mocked(getActivityLaps).mockResolvedValue({
      items: [lap],
      primary_group: 'full',
      groups: { full: group(4000.3, 1), '1000m': group(1000, 4), '400m': group(400, 10) },
    });
    renderPage();

    const picker = await screen.findByRole('group', { name: '圈组' });
    expect(within(picker).getByRole('button', { name: /全程/ })).toHaveAttribute('aria-pressed', 'true');
    const table = await screen.findByRole('table');
    expect(within(table).getAllByRole('row')).toHaveLength(2);

    fireEvent.click(within(picker).getByRole('button', { name: /1000 米/ }));
    expect(within(table).getAllByRole('row')).toHaveLength(5);

    fireEvent.click(within(picker).getByRole('button', { name: /400 米/ }));
    expect(within(table).getAllByRole('row')).toHaveLength(11);
    expect(getActivity).toHaveBeenCalledTimes(1);
    expect(screen.getByText('275 W')).toBeInTheDocument();
    expect(screen.getByText('平均步幅').parentElement).toHaveTextContent('—');
    expect(screen.getByText('训练负荷 · COROS').nextElementSibling).toHaveTextContent(/^83$/);
    expect(screen.getByText('阈值')).toBeInTheDocument();
    expect(screen.getByText('高效')).toBeInTheDocument();
  });

  it('英文界面按英文枚举显示训练重点与运动表现', async () => {
    setLocale('en-US');
    vi.mocked(getActivity).mockResolvedValue({
      ...detail,
      training_focus: 'Threshold',
      performance: 'Productive',
    });
    renderPage();

    expect(await screen.findByText('Training focus')).toBeInTheDocument();
    expect(screen.getByText('Threshold')).toBeInTheDocument();
    expect(screen.getByText('Productive')).toBeInTheDocument();
  });

  it('展示已保存的分段数值和缺失值', async () => {
    vi.mocked(getActivityLaps).mockResolvedValue({
      items: [{ lap_index: 1, distance_m: 45, duration_s: 20, avg_pace_s_per_km: 444, avg_hr: 145, max_hr: null }],
    });
    renderPage();

    const row = within(await screen.findByRole('table', { name: '' })).getByText('45').closest('tr');
    expect(getActivityLaps).toHaveBeenCalledWith(7);
    expect(row).toHaveTextContent('0:00:20');
    expect(row).toHaveTextContent('7:24');
    expect(row).toHaveTextContent('145');
    expect(row).toHaveTextContent('—');
  });

  it('分段请求失败后可重试并显示空态', async () => {
    vi.mocked(getActivityLaps).mockRejectedValueOnce(new Error('synthetic error'));
    renderPage();
    expect(await screen.findByRole('alert')).toHaveTextContent('分段读取失败');
    fireEvent.click(screen.getByRole('button', { name: '重试分段' }));
    expect(await screen.findByText('该活动暂无分段数据')).toBeInTheDocument();
    expect(getActivityLaps).toHaveBeenCalledTimes(2);
  });
  it('编辑标题与备注后 PATCH 只带这两个字段并重新取详情', async () => {
    renderPage();
    await screen.findByText(/晨跑 5K/);

    fireEvent.click(screen.getByRole('button', { name: '编辑' }));
    fireEvent.change(screen.getByLabelText('标题'), { target: { value: '节奏跑 5K' } });
    fireEvent.change(screen.getByLabelText('备注'), { target: { value: '风大，体感偏累' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));

    await waitFor(() => {
      expect(vi.mocked(patchActivity)).toHaveBeenCalledWith('7', {
        title: '节奏跑 5K',
        note: '风大，体感偏累',
      });
    });
    await waitFor(() => {
      expect(vi.mocked(getActivity)).toHaveBeenCalledTimes(2);
    });
  });

  it('清空标题时提交 null，而不是空字符串', async () => {
    renderPage();
    await screen.findByText(/晨跑 5K/);

    fireEvent.click(screen.getByRole('button', { name: '编辑' }));
    fireEvent.change(screen.getByLabelText('标题'), { target: { value: '   ' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));

    await waitFor(() => {
      expect(vi.mocked(patchActivity)).toHaveBeenCalledWith('7', { title: null, note: null });
    });
  });

  it('无 GPS 采样点时显示空态，不渲染地图', async () => {
    renderPage();
    await screen.findByText(/晨跑 5K/);
    expect(await screen.findByText('该活动没有 GPS 轨迹')).toBeInTheDocument();
    expect(screen.queryByTestId('track-map')).not.toBeInTheDocument();
  });

  it('有真实坐标点时绘制轨迹并标注采样数', async () => {
    vi.mocked(getActivityStreams).mockResolvedValue({
      activity_id: 7,
      stream_type: 'gps',
      sampled: true,
      original_points: 120,
      points: [
        { t: 0, lat: 31.1, lon: 104.1 },
        { t: 10, lat: 31.2, lon: 104.2 },
        { t: 20, lat: 31.3, lon: 104.3 },
      ],
    });
    renderPage();
    await screen.findByText(/晨跑 5K/);
    expect(await screen.findByTestId('track-map')).toHaveAttribute('data-points', '3');
    expect(screen.getByText(/采样点 3 \/ 原始 120/)).toBeInTheDocument();
  });

  it('逐点心率有采样时绘图；配速无采样时显示空态', async () => {
    vi.mocked(getActivityStreams).mockImplementation((_id, params) => {
      if (params?.type === 'hr') {
        return Promise.resolve({
          activity_id: 7,
          stream_type: 'hr',
          sampled: true,
          original_points: 120,
          points: [
            { t: 0, v: 120 },
            { t: 60, v: 150 },
            { t: 120, v: 160 },
          ],
        });
      }
      return Promise.resolve({
        activity_id: 7,
        stream_type: params?.type ?? 'gps',
        sampled: true,
        original_points: 0,
        points: [],
      });
    });
    renderPage();
    await screen.findByText(/晨跑 5K/);

    expect(await screen.findByLabelText('心率曲线')).toBeInTheDocument();
    expect(screen.getByText(/采样点 3 \/ 原始 120/)).toBeInTheDocument();
    expect(screen.getByText('该活动没有逐点配速')).toBeInTheDocument();
  });

  it('只读态展示备注、卡路里、下降与最佳配速等详情字段', async () => {
    vi.mocked(getActivity).mockResolvedValue({
      ...detail,
      best_pace_s_per_km: 300,
      calories: 320,
      elevation_loss_m: 12,
      note: '风大，体感偏累',
    });
    renderPage();

    expect(await screen.findByText('风大，体感偏累')).toBeInTheDocument();
    expect(screen.getByText(/320 kcal/)).toBeInTheDocument();
    expect(screen.getByText(/5:00 \/km/)).toBeInTheDocument();
    const lossField = screen.getByText('下降').closest('div');
    expect(lossField).toHaveTextContent('12 m');
  });

  it('确认删除后调用 DELETE 并回到列表；取消则不请求', async () => {
    renderPage();
    await screen.findByText(/晨跑 5K/);
    // 取消：关闭对话框，不发请求（原 window.confirm 返回 false 的语义）
    fireEvent.click(screen.getByRole('button', { name: '删除' }));
    fireEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: '取消' }));
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    expect(vi.mocked(deleteActivity)).not.toHaveBeenCalled();

    // 确认：对话框内的“删除”才会发出 DELETE（原 window.confirm 返回 true 的语义）
    fireEvent.click(screen.getByRole('button', { name: '删除' }));
    fireEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: '删除' }));

    await waitFor(() => {
      expect(vi.mocked(deleteActivity)).toHaveBeenCalledWith('7');
    });
    expect(await screen.findByText('活动列表页')).toBeInTheDocument();
  });
});

it('shows Garmin load provenance, zero values and Garmin lap metrics', async () => {
  vi.mocked(getActivity).mockResolvedValue({
    ...detail,
    sources: ['garmin_mcp'],
    training_load: 0,
    training_load_source: 'garmin_mcp',
    avg_cadence_spm: 171,
    avg_stride_m: 1.12,
    avg_power_w: 248,
  });
  vi.mocked(getActivityLaps).mockResolvedValue({
    items: [{
      lap_index: 1, distance_m: 1000, duration_s: 348, avg_pace_s_per_km: 400,
      avg_hr: 145, max_hr: null, avg_power_w: 0, elevation_gain_m: 0,
    }],
  });

  renderPage();

  const label = await screen.findByText('训练负荷 · Garmin');
  expect(label.nextElementSibling).toHaveTextContent(/^0$/);
  expect(screen.getByText('171 spm')).toBeInTheDocument();
  expect(screen.queryByText('— bpm')).not.toBeInTheDocument();
  const lapRow = await screen.findByRole('row', { name: /1000/ });
  expect(within(lapRow).getByText('0 W')).toBeInTheDocument();
  expect(within(lapRow).getByText('0 m')).toBeInTheDocument();
});


it.each([
  ['garmin_mcp', ' · Garmin'],
  ['coros_mcp', ' · COROS'],
  [null, ''],
] as const)('keeps load provenance %s across a live language switch', async (source, suffix) => {
  vi.mocked(getActivity).mockResolvedValue({
    ...detail,
    sources: ['coros_mcp', 'garmin_mcp'],
    training_load: source ? 83 : null,
    training_load_source: source,
  });
  renderPage();

  const label = await screen.findByText(`训练负荷${suffix}`);
  expect(label.nextElementSibling).toHaveTextContent(source ? /^83$/ : /^—$/);
  act(() => setLocale('en-US'));

  expect(await screen.findByText(`Training load${suffix}`)).toBeInTheDocument();
  expect(getActivity).toHaveBeenCalledTimes(1);
});
