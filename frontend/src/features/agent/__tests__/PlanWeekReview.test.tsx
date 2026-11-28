import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import PlanWeekReview from '../PlanWeekReview';

afterEach(() => vi.unstubAllGlobals());

it('uses the user-selected candidate and current week revision before refreshing progress', async () => {
  const plan = { id: 7, weeks: [{ week_index: 1, sessions: [
    { id: 9, session_date: '2026-11-25', match_revision: 4, matched_activity_id: null },
  ] }] };
  const payload = { action: 'match', plan_id: 7, session_id: 9, match_revision: 4, activity_id: 22 };
  let applied = false;
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (url.endsWith('/match-preview')) return Response.json({ sessions: [{
      session_id: 9, status: 'ambiguous', candidates: [
        { activity_id: 21, local_date: '2026-11-25', score: 82 },
        { activity_id: 22, local_date: '2026-11-25', score: 81 },
      ],
    }] });
    if (url.endsWith('/progress')) return Response.json({
      completed_sessions: applied ? 1 : 0, planned_sessions: 1, adjusted_sessions: 0, missed_sessions: 0,
      confirmed_running_distance_m: applied ? 5000 : 0,
    });
    const body = JSON.parse(String(init?.body));
    if (url.endsWith('/approvals')) {
      expect(body).toEqual(payload);
      return Response.json({ approval_token: 'fake-ticket' });
    }
    expect(body).toEqual({ intent: payload, approval_token: 'fake-ticket' });
    applied = true;
    return Response.json(plan);
  }));
  render(<MemoryRouter><PlanWeekReview plan={plan} onPlan={() => undefined} /></MemoryRouter>);
  expect(await screen.findByText(/多个候选/)).toBeVisible();
  expect(applied).toBe(false);
  fireEvent.click((await screen.findAllByRole('button', { name: '确认匹配' }))[1]);
  expect(await screen.findByText(/已完成 1 \/ 1/)).toBeVisible();
  expect(applied).toBe(true);
});
