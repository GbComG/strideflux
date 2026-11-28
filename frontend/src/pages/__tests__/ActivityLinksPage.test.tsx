import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, expect, it, vi } from 'vitest';
import { decideActivityLink, getLinkCandidates, getLinkHistory } from '../../api/activityLinks';
import type { LinkCandidate, LinkHistory } from '../../api/activityLinks';
import ActivityLinksPage from '../ActivityLinksPage';

vi.mock('../../api/activityLinks', () => ({
  decideActivityLink: vi.fn(),
  getLinkCandidates: vi.fn(),
  getLinkHistory: vi.fn(),
}));
vi.mock('../../hooks/useUserTimeZone', () => ({
  useUserTimeZone: () => ({ timeZone: 'Asia/Shanghai', status: 'ready' }),
}));

const candidate: LinkCandidate = {
  target: { activity_id: 1, source_id: 10, source_type: 'garmin_mcp', started_at: '2026-11-01T01:00:00Z',
    activity_type: 'running', distance_m: 5000, duration_s: 1800 },
  duplicate: { activity_id: 2, source_id: 20, source_type: 'coros_mcp', started_at: '2026-11-01T01:00:30Z',
    activity_type: 'running', distance_m: 5010, duration_s: 1802 },
  confidence: 1, evidence: { start_delta_s: 30, distance_ratio: 0.002, duration_ratio: 0.001,
    fingerprint: 'strong', gps_start_delta_m: null },
  ambiguous: true,
};
const linked: LinkHistory = { ...candidate, revision: 7, primary_source_id: 10, action: 'confirm',
  state: 'linked', created_at: '2026-11-01T01:30:00Z' };
const unlinked: LinkHistory = { ...linked, revision: 8, action: 'unlink', state: 'unlinked' };

beforeEach(() => vi.clearAllMocks());

it('shows match evidence and sends a decision only on an explicit action', async () => {
  vi.mocked(getLinkCandidates).mockResolvedValueOnce({ items: [candidate], next_offset: null })
    .mockResolvedValue({ items: [], next_offset: null });
  vi.mocked(getLinkHistory).mockResolvedValueOnce({ items: [], next_offset: null })
    .mockResolvedValue({ items: [linked], next_offset: null });
  vi.mocked(decideActivityLink).mockResolvedValue(linked);
  render(<MemoryRouter><ActivityLinksPage /></MemoryRouter>);
  expect(await screen.findByText(/开始相差 30 秒/)).toBeInTheDocument();
  expect(screen.getByText(/请核对候选是否为同一次训练/)).toBeInTheDocument();
  expect(decideActivityLink).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: '确认关联' }));
  expect(await screen.findByRole('button', { name: '撤销关联' })).toBeInTheDocument();
  expect(decideActivityLink).toHaveBeenCalledWith(candidate, 'confirm', 0, undefined);
});

it('uses the current audit revision for restoring a previously unlinked pair', async () => {
  vi.mocked(getLinkCandidates).mockResolvedValue({ items: [], next_offset: null });
  vi.mocked(getLinkHistory).mockResolvedValue({ items: [unlinked], next_offset: null });
  vi.mocked(decideActivityLink).mockResolvedValue(linked);
  render(<MemoryRouter><ActivityLinksPage /></MemoryRouter>);
  fireEvent.click(await screen.findByRole('button', { name: '恢复关联' }));
  await waitFor(() => expect(decideActivityLink).toHaveBeenCalledWith(unlinked, 'restore', 8, undefined));
});
