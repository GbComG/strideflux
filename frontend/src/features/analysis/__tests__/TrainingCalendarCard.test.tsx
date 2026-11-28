import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import TrainingCalendarCard from '../TrainingCalendarCard';

const A = '2026-11-01T07:00:00+00:00';
const B = '2026-11-02T08:00:00+00:00';
const C = '2026-11-03T08:00:00+00:00';

afterEach(() => vi.unstubAllGlobals());

it('uses server day boundaries, shows empty days and links through existing activity detail', async () => {
  const transport = vi.fn(async (input: string) => {
    const url = new URL(input, 'http://localhost');
    if (url.pathname.endsWith('/frequency')) return Response.json({
      timezone: 'America/Los_Angeles', range_start: A, range_end: C,
      activity_count: 1, active_days: 1, includes_simulated: false, activity_type: null,
      group_by: url.searchParams.get('group_by'),
      buckets: [{ bucket: '2026-W44', activity_count: 1, active_days: 1 }],
      days: [
        { date: '2026-11-01', start: A, end: B, activity_count: 1, activity_types: { cycling: 1 } },
        { date: '2026-11-02', start: B, end: C, activity_count: 0, activity_types: {} },
      ],
    });
    expect(Object.fromEntries(url.searchParams)).toEqual({
      start: A, end: B, end_exclusive: 'true', include_simulated: 'false', page: '1', page_size: '20',
    });
    return Response.json({ total: 1, items: [{
      id: 42, title: '隔离骑行记录', started_at: '2026-11-01T09:30:00Z', activity_type: 'cycling',
    }] });
  });
  vi.stubGlobal('fetch', transport);
  render(<MemoryRouter><TrainingCalendarCard query={{ range: 'month', include_simulated: false }} /></MemoryRouter>);
  expect(await screen.findByText(/1 个训练日.*1 次活动.*America/)).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: '2026-11-02，0 次活动' }));
  expect(screen.getByText('2026-11-02 没有训练记录')).toBeVisible();
  expect(transport).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole('button', { name: '2026-11-01，1 次活动' }));
  const panel = screen.getByRole('region', { name: '2026-11-01 的活动' });
  expect(await within(panel).findByRole('link', { name: '隔离骑行记录' })).toHaveAttribute('href', '/activities/42');
  expect(within(panel).getByText(/2026-11-01 01:30/)).toBeVisible();
  fireEvent.change(screen.getByLabelText('频率分组'), { target: { value: 'month' } });
  expect(await screen.findByText('查看每月训练分布')).toBeVisible();
});
