import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import ActivitiesPage from '../ActivitiesPage';
import type { Activity, ActivityPage } from '../../api/types';
import { resetLocaleForTests, setLocale } from '../../i18n';

vi.mock('../../api/activities', () => ({
  listActivities: vi.fn(),
}));

vi.mock('../../hooks/useUserTimeZone', () => ({
  useUserTimeZone: () => ({
    status: 'ready',
    timeZone: 'Asia/Tokyo',
    fallback: false,
    error: null,
  }),
}));

import { listActivities } from '../../api/activities';

const activity: Activity = {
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
};

function pageOf(total: number, page = 1): ActivityPage {
  return { page, page_size: 20, total, items: [activity] };
}

function renderPage() {
  return render(
    <MemoryRouter>
      <ActivitiesPage />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  resetLocaleForTests();
  vi.mocked(listActivities).mockImplementation((params) =>
    Promise.resolve(pageOf(41, params?.page ?? 1)),
  );
});

afterEach(() => resetLocaleForTests());

describe('ActivitiesPage 分页与搜索', () => {
  it('语言切换后表头从中文更新为英文，不使用旧缓存', async () => {
    renderPage();
    expect(await screen.findByText('距离 (km)')).toBeInTheDocument();

    await act(async () => setLocale('en-US'));
    expect(await screen.findByText('Distance (km)')).toBeInTheDocument();
    expect(screen.queryByText('距离 (km)')).not.toBeInTheDocument();
  });

  it('显示总数与页码，下一页请求 page=2', async () => {
    renderPage();
    expect(await screen.findByText('共 41 条 · 第 1 / 3 页')).toBeInTheDocument();
    expect(vi.mocked(listActivities)).toHaveBeenCalledWith(
      expect.objectContaining({ page: 1, page_size: 20 }),
    );

    fireEvent.click(screen.getByRole('button', { name: '下一页' }));
    await waitFor(() => {
      expect(vi.mocked(listActivities)).toHaveBeenCalledWith(
        expect.objectContaining({ page: 2 }),
      );
    });
    expect(screen.getByText('共 41 条 · 第 2 / 3 页')).toBeInTheDocument();
  });

  it('搜索会带上 q 并回到第一页，清除后恢复', async () => {
    renderPage();
    await screen.findByText('共 41 条 · 第 1 / 3 页');

    fireEvent.change(screen.getByLabelText('搜索训练记录'), { target: { value: '晨跑' } });
    fireEvent.click(screen.getByRole('button', { name: '搜索' }));

    await waitFor(() => {
      expect(vi.mocked(listActivities)).toHaveBeenCalledWith(
        expect.objectContaining({ page: 1, q: '晨跑' }),
      );
    });

    fireEvent.click(screen.getByRole('button', { name: '清除筛选' }));
    await waitFor(() => {
      expect(vi.mocked(listActivities)).toHaveBeenLastCalledWith(
        expect.objectContaining({ page: 1, q: undefined }),
      );
    });
  });

  it('类型筛选会带上 activity_type 并回到第一页', async () => {
    renderPage();
    await screen.findByText('共 41 条 · 第 1 / 3 页');
    fireEvent.click(screen.getByRole('button', { name: '下一页' }));
    await waitFor(() => {
      expect(vi.mocked(listActivities)).toHaveBeenCalledWith(expect.objectContaining({ page: 2 }));
    });

    fireEvent.change(screen.getByLabelText('类型'), { target: { value: 'strength_training' } });
    await waitFor(() => {
      expect(vi.mocked(listActivities)).toHaveBeenLastCalledWith(
        expect.objectContaining({ page: 1, activity_type: 'strength_training' }),
      );
    });
  });

  it('距离与心率下限按 km→米、bpm 下发并回到第一页', async () => {
    renderPage();
    await screen.findByText('共 41 条 · 第 1 / 3 页');

    fireEvent.change(screen.getByLabelText('距离下限 km'), { target: { value: '5' } });
    fireEvent.change(screen.getByLabelText('心率下限 bpm'), { target: { value: '130' } });

    await waitFor(() => {
      expect(vi.mocked(listActivities)).toHaveBeenLastCalledWith(
        expect.objectContaining({ page: 1, distance_min: 5000, hr_min: 130 }),
      );
    });
  });

  it('距离与心率上限按 km→米、bpm 下发', async () => {
    renderPage();
    await screen.findByText('共 41 条 · 第 1 / 3 页');

    fireEvent.change(screen.getByLabelText('距离上限 km'), { target: { value: '10' } });
    fireEvent.change(screen.getByLabelText('心率上限 bpm'), { target: { value: '160' } });

    await waitFor(() => {
      expect(vi.mocked(listActivities)).toHaveBeenLastCalledWith(
        expect.objectContaining({ page: 1, distance_max: 10000, hr_max: 160 }),
      );
    });
  });

  it('下限大于上限时省略该范围参数并给出提示', async () => {
    renderPage();
    await screen.findByText('共 41 条 · 第 1 / 3 页');

    fireEvent.change(screen.getByLabelText('距离下限 km'), { target: { value: '12' } });
    fireEvent.change(screen.getByLabelText('距离上限 km'), { target: { value: '5' } });
    fireEvent.change(screen.getByLabelText('心率下限 bpm'), { target: { value: '180' } });
    fireEvent.change(screen.getByLabelText('心率上限 bpm'), { target: { value: '120' } });

    expect(await screen.findByText('距离下限不能大于上限')).toBeInTheDocument();
    expect(screen.getByText('心率下限不能大于上限')).toBeInTheDocument();
    await waitFor(() => {
      const last = vi.mocked(listActivities).mock.calls.at(-1)?.[0];
      expect(last?.distance_min).toBeUndefined();
      expect(last?.distance_max).toBeUndefined();
      expect(last?.hr_min).toBeUndefined();
      expect(last?.hr_max).toBeUndefined();
    });
  });

  it('清除筛选同时重置距离与心率阈值', async () => {
    renderPage();
    await screen.findByText('共 41 条 · 第 1 / 3 页');

    fireEvent.change(screen.getByLabelText('距离下限 km'), { target: { value: '5' } });
    fireEvent.change(screen.getByLabelText('心率上限 bpm'), { target: { value: '150' } });
    await waitFor(() => {
      expect(vi.mocked(listActivities)).toHaveBeenLastCalledWith(
        expect.objectContaining({ distance_min: 5000, hr_max: 150 }),
      );
    });

    fireEvent.click(screen.getByRole('button', { name: '清除筛选' }));
    await waitFor(() => {
      expect(vi.mocked(listActivities)).toHaveBeenLastCalledWith(
        expect.objectContaining({ distance_min: undefined, distance_max: undefined, hr_min: undefined, hr_max: undefined }),
      );
    });
  });

  it('勾选包含模拟数据后带上 include_simulated，清除后恢复排除', async () => {
    renderPage();
    await screen.findByText('共 41 条 · 第 1 / 3 页');

    fireEvent.click(screen.getByLabelText('包含模拟数据'));
    await waitFor(() => {
      expect(vi.mocked(listActivities)).toHaveBeenLastCalledWith(
        expect.objectContaining({ include_simulated: true }),
      );
    });

    fireEvent.click(screen.getByRole('button', { name: '清除筛选' }));
    await waitFor(() => {
      expect(vi.mocked(listActivities)).toHaveBeenLastCalledWith(
        expect.objectContaining({ include_simulated: undefined }),
      );
    });
  });

  it('时间筛选会带上 start 并回到第一页', async () => {
    renderPage();
    await screen.findByText('共 41 条 · 第 1 / 3 页');
    fireEvent.click(screen.getByRole('button', { name: '下一页' }));
    await waitFor(() => {
      expect(vi.mocked(listActivities)).toHaveBeenCalledWith(expect.objectContaining({ page: 2 }));
    });

    fireEvent.change(screen.getByLabelText('时间'), { target: { value: '30' } });
    await waitFor(() => {
      const last = vi.mocked(listActivities).mock.calls.at(-1)?.[0];
      expect(last?.page).toBe(1);
      const ageMs = Date.now() - new Date(last?.start ?? '').getTime();
      expect(ageMs).toBeGreaterThan(29 * 24 * 3600 * 1000);
      expect(ageMs).toBeLessThan(31 * 24 * 3600 * 1000);
    });
  });
});
