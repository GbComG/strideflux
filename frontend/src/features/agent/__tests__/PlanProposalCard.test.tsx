import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import PlanProposalCard from '../PlanProposalCard';

afterEach(() => vi.unstubAllGlobals());

it('requires separate user actions for saving, confirmation and activation', async () => {
  const actions: string[] = [];
  const key = 'da685063-5efb-4f75-9aca-a6d123461dfd';
  const mock = vi.fn(async (path: string, options: RequestInit) => {
    if (path.includes('/by-request/')) return Response.json(null);
    const body = JSON.parse(String(options.body));
    if (path.endsWith('/approvals')) {
      if (body.action === 'save') expect(body.request_key).toBe(key);
      return Response.json({ approval_token: 'stub' });
    }
    expect(body.approval_token).toBe('stub');
    actions.push(body.intent.action);
    return Response.json({ id: 22, status: actions.length === 1 ? 'draft' : actions.length === 2 ? 'confirmed' : 'active' });
  });
  vi.stubGlobal('fetch', mock);
  render(<PlanProposalCard requestKey={key} preview={{ draft: { title: '草案',
    weeks: [{ week_start: '2026-11-23', week_end: '2026-11-29',
      sessions: [{ session_date: '2026-11-26', session_type: 'running', target_distance_m: 5000 }] }],
  } }} />);
  expect(actions).toEqual([]);
  fireEvent.click(await screen.findByRole('button', { name: '保存草案' }));
  expect(await screen.findByRole('button', { name: '确认计划' })).toBeVisible();
  expect(actions).toEqual(['save']);
  fireEvent.click(screen.getByRole('button', { name: '确认计划' }));
  expect(await screen.findByRole('button', { name: '激活计划' })).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: '激活计划' }));
  await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('计划已激活'));
  expect(actions).toEqual(['save', 'confirm', 'activate']);
});
