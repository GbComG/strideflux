import { render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import WeekBarChart from '../WeekBarChart';
import { buildWeekSlots } from '../../lib/week';
import { summaryFixture, volumeFixture } from '../../test/fixtures';

const slots = buildWeekSlots(
  summaryFixture.range_start_local,
  summaryFixture.as_of_local,
  summaryFixture.timezone,
  volumeFixture.buckets,
);

describe('WeekBarChart', () => {
  it('渲染七个槽位', () => {
    render(<WeekBarChart slots={slots} />);
    expect(screen.getByTestId('week-bar-chart')).toBeInTheDocument();
    expect(screen.getAllByTestId(/week-slot-/)).toHaveLength(7);
  });

  it('无活动日显示“无”，不补 0.0 柱', () => {
    render(<WeekBarChart slots={slots} />);
    const emptySlot = screen.getByTestId('week-slot-2026-11-17');
    expect(within(emptySlot).getByText('无')).toBeInTheDocument();
    expect(emptySlot.querySelector('[title]')).toBeNull();
  });

  it('未来日期显示未来且不画柱', () => {
    render(<WeekBarChart slots={slots} />);
    const futureSlot = screen.getByTestId('week-slot-2026-11-19');
    expect(within(futureSlot).getByText('未来')).toBeInTheDocument();
    expect(futureSlot.querySelector('[title]')).toBeNull();
  });

  it('有值日显示当天桶值，当前日高亮', () => {
    render(<WeekBarChart slots={slots} />);
    expect(within(screen.getByTestId('week-slot-2026-11-16')).getByText('5.00 km')).toBeInTheDocument();
    expect(within(screen.getByTestId('week-slot-2026-11-18')).getByText('8.00 km')).toBeInTheDocument();
    expect(screen.getByTestId('week-slot-2026-11-18')).toHaveAttribute('data-kind', 'recorded');
  });
});
