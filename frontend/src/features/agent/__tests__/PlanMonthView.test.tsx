import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import PlanMonthView from '../PlanMonthView';
import type { PlanVersionContent } from '../../../api/trainingAssets';

const plan: PlanVersionContent = {
  plan_id: 'p1', version: 3, modified_at: '2026-11-29T10:00:00Z', reason: '赛前 8 周', diff_summary: '',
  confirmed_by_user: true, effective_from: '2026-11-02',
  weeks: [
    { sessions: [
      { day: 'mon', kind: 'rest' },
      { day: 'tue', kind: 'quality', distance_km: 8, intensity: 'threshold', hr_cap: 168 },
      { day: 'sun', kind: 'long', distance_km: 21, intensity: 'easy', hr_cap: 150 },
    ] },
    { sessions: [
      { day: 'wed', kind: 'easy', distance_km: 10, hr_cap: 145 },
    ] },
  ],
};

describe('PlanMonthView', () => {
  it('按生效日把 JSON 周次映射到真实日期并显示强度', () => {
    render(<PlanMonthView plan={plan} />);
    expect(screen.getByText('2026-11')).toBeTruthy();
    // 2026-11-02 是周一（rest），11-03 周二质量课，11-08 周日长距离
    expect(screen.getByRole('button', { name: /2休/ })).toBeTruthy();
    expect(screen.getByRole('button', { name: /3\s*8km/ })).toBeTruthy();
    expect(screen.getByRole('button', { name: /8\s*21km/ })).toBeTruthy();
  });

  it('点击日期显示当日安排，可切换月份', () => {
    render(<PlanMonthView plan={plan} />);
    fireEvent.click(screen.getByRole('button', { name: /3\s*8km/ }));
    expect(screen.getByText('quality')).toBeTruthy();
    expect(screen.getByText('168')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: '下个月' }));
    expect(screen.getByText('2026-12')).toBeTruthy();
    expect(screen.getByRole('button', { name: '上个月' })).toBeTruthy();
  });

  it('没有生效日期时明确标注锚点为本周', () => {
    render(<PlanMonthView plan={{ ...plan, confirmed_by_user: false, effective_from: null }} />);
    expect(screen.getByText(/计划尚未确认生效/)).toBeTruthy();
  });
});
