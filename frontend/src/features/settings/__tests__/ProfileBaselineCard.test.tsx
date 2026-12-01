import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import ProfileBaselineCard from '../ProfileBaselineCard';
import { ToastProvider } from '../../../components/Toast';
import { ApiError } from '../../../api/client';
import { useUserTimeZone, resetUserTimeZoneCache } from '../../../hooks/useUserTimeZone';
import type { Profile } from '../../../api/types';

vi.mock('../../../api/profile', () => ({
  getProfile: vi.fn(),
  updateProfile: vi.fn(),
}));

vi.mock('../../../api/analysis', () => ({
  getAnalysisSummary: vi.fn(),
}));

import { getProfile, updateProfile } from '../../../api/profile';
import { getAnalysisSummary } from '../../../api/analysis';

function TimeZoneProbe() {
  const snapshot = useUserTimeZone();
  return <div data-testid="tz-probe">{snapshot.timeZone}</div>;
}

const profile: Profile = {
  display_name: 'Runner',
  weight_kg: null,
  height_cm: null,
  birth_year: null,
  hr_max: 188,
  hr_rest: null,
  hr_lthr: null,
  timezone: 'Asia/Shanghai',
  hr_zone_model: 'percent_max',
  hr_zones: null,
  preferred_units: 'metric',
  week_start: 1,
  exclude_simulated: true,
  custom_activity_types: null,
};

function renderCard() {
  return render(
    <ToastProvider>
      <ProfileBaselineCard />
    </ToastProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  resetUserTimeZoneCache();
  vi.mocked(getProfile).mockResolvedValue(profile);
  vi.mocked(updateProfile).mockResolvedValue(profile);
  vi.mocked(getAnalysisSummary).mockResolvedValue({ timezone: 'Asia/Shanghai' } as never);
});

describe('ProfileBaselineCard 身体指标与基线', () => {
  it('回填后端档案的已有字段', async () => {
    renderCard();
    await screen.findByLabelText('最大心率（bpm）');
    expect(screen.getByLabelText('最大心率（bpm）')).toHaveValue('188');
    expect(screen.getByLabelText('时区')).toHaveValue('Asia/Shanghai');
    expect(screen.getByLabelText('展示单位')).toHaveValue('metric');
    expect(screen.getByLabelText('一周起始')).toHaveValue('1');
  });

  it('保存时回传已填基线，空数值字段省略不清空', async () => {
    renderCard();
    await screen.findByLabelText('静息心率（bpm）');

    fireEvent.change(screen.getByLabelText('静息心率（bpm）'), { target: { value: '54' } });
    fireEvent.click(screen.getByRole('button', { name: '保存基线' }));

    await waitFor(() => {
      expect(updateProfile).toHaveBeenCalledWith(
        expect.objectContaining({
          hr_max: 188,
          hr_rest: 54,
          timezone: 'Asia/Shanghai',
          hr_zone_model: 'karvonen',
          preferred_units: 'metric',
          week_start: 1,
          exclude_simulated: true,
          display_name: 'Runner',
        }),
      );
    });
  });

  it('心率区间默认按 HRR：历史 percent_max 显示并回传 karvonen', async () => {
    renderCard();
    const select = await screen.findByLabelText('心率区间模型');
    expect(select).toHaveValue('karvonen');
    expect(screen.getByText(/心率储备/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '保存基线' }));
    await waitFor(() => {
      expect(updateProfile).toHaveBeenCalledWith(expect.objectContaining({ hr_zone_model: 'karvonen' }));
    });
  });

  it('前端预检拦截越界心率，不发起请求', async () => {
    renderCard();
    await screen.findByLabelText('最大心率（bpm）');

    fireEvent.change(screen.getByLabelText('最大心率（bpm）'), { target: { value: '400' } });
    fireEvent.click(screen.getByRole('button', { name: '保存基线' }));

    expect(await screen.findByText('最大心率需在 60–260 bpm 之间')).toBeInTheDocument();
    expect(updateProfile).not.toHaveBeenCalled();
  });

  it('karvonen 模型缺静息心率时给出基线指引', async () => {
    renderCard();
    await screen.findByLabelText('心率区间模型');

    fireEvent.change(screen.getByLabelText('心率区间模型'), { target: { value: 'karvonen' } });
    const warning = await screen.findByText(/即可查看心率区间分布/);
    expect(warning.textContent).toContain('静息心率');
  });

  it('保存成功后新时区即时写入共享缓存，无需刷新页面', async () => {
    render(
      <ToastProvider>
        <ProfileBaselineCard />
        <TimeZoneProbe />
      </ToastProvider>,
    );
    await screen.findByTestId('tz-probe');
    expect(screen.getByTestId('tz-probe')).toHaveTextContent('Asia/Shanghai');

    fireEvent.change(screen.getByLabelText('时区'), { target: { value: 'Asia/Tokyo' } });
    fireEvent.click(screen.getByRole('button', { name: '保存基线' }));

    await waitFor(() => {
      expect(screen.getByTestId('tz-probe')).toHaveTextContent('Asia/Tokyo');
    });
  });

  it('后端 422 错误归一化后展示在卡片内', async () => {
    vi.mocked(updateProfile).mockRejectedValue(
      new ApiError({
        code: 'VALIDATION_ERROR',
        message: '请求参数未通过校验',
        http_status: 422,
        detail: [{ msg: 'hr_max 必须 ≤ 260' }],
      }),
    );
    renderCard();
    await screen.findByRole('button', { name: '保存基线' });

    fireEvent.click(screen.getByRole('button', { name: '保存基线' }));
    expect(await screen.findByText(/hr_max 必须 ≤ 260/)).toBeInTheDocument();
  });
});
