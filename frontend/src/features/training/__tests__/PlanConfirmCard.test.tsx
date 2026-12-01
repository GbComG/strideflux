import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../../api/client';
import PlanConfirmCard from '../PlanConfirmCard';

const getTrainingAssets = vi.fn();
const getTrainingPlan = vi.fn();
const confirmTrainingPlan = vi.fn();

vi.mock('../../../api/trainingAssets', () => ({
  getTrainingAssets: (...args: unknown[]) => getTrainingAssets(...args),
  getTrainingPlan: (...args: unknown[]) => getTrainingPlan(...args),
  confirmTrainingPlan: (...args: unknown[]) => confirmTrainingPlan(...args),
}));

function snapshot(plans: { plan_id: string; latest: number; versions: number }[]) {
  return { root: 'x', plans, logs: [], reviews: { weekly: [], monthly: [], cycle: [] }, body_metrics: false };
}

function plan(overrides: Record<string, unknown> = {}) {
  return {
    plan_id: 'p1', version: 1, modified_at: '2026-11-29T12:00:00',
    reason: '模型草案', diff_summary: '第1周周二：轻松跑→节奏跑',
    confirmed_by_user: false, effective_from: null, weeks: [], ...overrides,
  };
}

beforeEach(() => {
  getTrainingAssets.mockReset();
  getTrainingPlan.mockReset();
  confirmTrainingPlan.mockReset();
});

describe('PlanConfirmCard', () => {
  it('没有计划时给出明确说明而不是空白', async () => {
    getTrainingAssets.mockResolvedValue(snapshot([]));
    render(<PlanConfirmCard />);
    await waitFor(() => expect(screen.getByText(/还没有计划草稿/)).toBeTruthy());
  });

  it('展示草稿内容并可确认生效', async () => {
    getTrainingAssets.mockResolvedValue(snapshot([{ plan_id: 'p1', latest: 1, versions: 1 }]));
    getTrainingPlan.mockResolvedValueOnce(plan()).mockResolvedValue(plan({ version: 2, confirmed_by_user: true, effective_from: '2026-12-01' }));
    confirmTrainingPlan.mockResolvedValue({
      plan_id: 'p1', version: 2, confirmed_by_user: true, effective_from: '2026-12-01', message: '已确认生效',
    });

    render(<PlanConfirmCard />);
    await waitFor(() => expect(screen.getByText('模型草案')).toBeTruthy());
    expect(screen.getByText('草稿（未生效）')).toBeTruthy();

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: '确认生效' }));
    });

    await waitFor(() => expect(screen.getByText(/已确认 v2/)).toBeTruthy());
    expect(confirmTrainingPlan).toHaveBeenCalledWith('p1', 1, expect.stringMatching(/^\d{4}-\d{2}-\d{2}$/));
  });

  it('已生效的计划不再显示确认按钮', async () => {
    getTrainingAssets.mockResolvedValue(snapshot([{ plan_id: 'p1', latest: 2, versions: 2 }]));
    getTrainingPlan.mockResolvedValue(plan({ version: 2, confirmed_by_user: true, effective_from: '2026-12-01' }));

    render(<PlanConfirmCard />);
    await waitFor(() => expect(screen.getByText('已生效')).toBeTruthy());
    expect(screen.queryByRole('button', { name: '确认生效' })).toBeNull();
  });

  it('确认失败时展示错误码', async () => {
    getTrainingAssets.mockResolvedValue(snapshot([{ plan_id: 'p1', latest: 1, versions: 1 }]));
    getTrainingPlan.mockResolvedValue(plan());
    confirmTrainingPlan.mockRejectedValue(new ApiError({ code: 'VALIDATION_ERROR', message: '生效日期缺失' }));

    render(<PlanConfirmCard />);
    await waitFor(() => expect(screen.getByText('模型草案')).toBeTruthy());
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: '确认生效' }));
    });
    await waitFor(() => expect(screen.getByRole('alert')).toBeTruthy());
    expect(screen.getByRole('alert').textContent).toContain('VALIDATION_ERROR');
  });
});
