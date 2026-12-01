import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../../api/client';
import ReviewsCard from '../ReviewsCard';

const listTrainingReviews = vi.fn();
const getTrainingReview = vi.fn();

vi.mock('../../../api/trainingAssets', () => ({
  listTrainingReviews: (...args: unknown[]) => listTrainingReviews(...args),
  getTrainingReview: (...args: unknown[]) => getTrainingReview(...args),
}));

beforeEach(() => {
  listTrainingReviews.mockReset();
  getTrainingReview.mockReset();
});

describe('ReviewsCard', () => {
  it('没有归档时给出明确说明', async () => {
    listTrainingReviews.mockResolvedValue({ kind: 'weekly', items: [] });
    render(<ReviewsCard />);
    await waitFor(() => expect(screen.getByText(/还没有归档的周复盘/)).toBeTruthy());
  });

  it('列出的复盘可点开查看正文', async () => {
    listTrainingReviews.mockResolvedValue({ kind: 'weekly', items: ['2026-W48', '2026-W47'] });
    getTrainingReview.mockResolvedValue({
      kind: 'weekly', review_id: '2026-W48',
      markdown: '# 2026-W48 周复盘\n\n本周没有训练记录。',
      payload: { week_id: '2026-W48' },
    });

    render(<ReviewsCard />);
    await waitFor(() => expect(screen.getByText('2026-W48')).toBeTruthy());
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: '2026-W48' }));
    });

    await waitFor(() => expect(screen.getByText(/本周没有训练记录/)).toBeTruthy());
    expect(getTrainingReview).toHaveBeenCalledWith('weekly', '2026-W48');

    fireEvent.click(screen.getByRole('button', { name: '收起' }));
    expect(screen.queryByText(/本周没有训练记录/)).toBeNull();
  });

  it('读取失败时展示错误码', async () => {
    listTrainingReviews.mockRejectedValue(new ApiError({ code: 'NOT_FOUND', message: '没有复盘' }));
    render(<ReviewsCard />);
    await waitFor(() => expect(screen.getByRole('alert')).toBeTruthy());
    expect(screen.getByRole('alert').textContent).toContain('NOT_FOUND');
  });
});
