import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import { TrainingPlanDetailPage, TrainingPlansPage } from '../TrainingPlansPage';

afterEach(() => vi.unstubAllGlobals());

it('shows loading and retry before showing the empty plan list', async () => {
  let finish!: (response: Response) => void;
  const fetcher = vi.fn()
    .mockImplementationOnce(() => new Promise<Response>((resolve) => { finish = resolve; }))
    .mockResolvedValueOnce(Response.json({ items: [], next_before_id: null }));
  vi.stubGlobal('fetch', fetcher);
  render(<MemoryRouter><TrainingPlansPage /></MemoryRouter>);
  expect(screen.getByRole('status', { name: '正在读取训练计划…' })).toBeVisible();
  finish(Response.json({ code: 'TEMPORARY', message: '暂时无法读取计划' }, { status: 503 }));
  expect(await screen.findByRole('alert')).toHaveTextContent('暂时无法读取计划');
  fireEvent.click(screen.getByRole('button', { name: '重试' }));
  expect(await screen.findByText('还没有已保存的训练计划。')).toBeVisible();
  expect(fetcher).toHaveBeenCalledTimes(2);
});

it('reads the selected plan from the API and shows its API error', async () => {
  const fetcher = vi.fn().mockResolvedValue(
    Response.json({ code: 'NOT_FOUND', message: '训练计划不存在' }, { status: 404 }),
  );
  vi.stubGlobal('fetch', fetcher);
  render(<MemoryRouter initialEntries={['/training-plans/99']}>
    <Routes><Route path="/training-plans/:id" element={<TrainingPlanDetailPage />} /></Routes>
  </MemoryRouter>);
  expect(await screen.findByRole('alert')).toHaveTextContent('训练计划不存在');
  expect(fetcher.mock.calls[0][0]).toMatch(/\/agent\/plans\/99$/);
  expect(screen.queryByRole('button', { name: '激活计划' })).toBeNull();
});

