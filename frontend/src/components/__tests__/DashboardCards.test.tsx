import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import MetricHeroCard from '../MetricHeroCard';
import HrCoverageCard from '../HrCoverageCard';
import { buildWeekSlots } from '../../lib/week';
import { noActivitySummaryFixture, summaryFixture, volumeFixture } from '../../test/fixtures';

const slots = buildWeekSlots(
  summaryFixture.range_start_local,
  summaryFixture.as_of_local,
  summaryFixture.timezone,
  volumeFixture.buckets,
);

describe('MetricHeroCard', () => {
  it('无活动时显示空态，不显示虚假 0 km', () => {
    render(
      <MetricHeroCard summary={noActivitySummaryFixture} slots={slots} loading={false} error={null} onRetry={() => {}} />,
    );
    expect(screen.getByText('本周没有符合统计范围的跑步活动')).toBeInTheDocument();
    expect(screen.queryByText('0.0')).not.toBeInTheDocument();
  });

  it('有活动时展示真实周跑量与七日柱图', () => {
    render(<MetricHeroCard summary={summaryFixture} slots={slots} loading={false} error={null} onRetry={() => {}} />);
    expect(screen.getByText('13.00')).toBeInTheDocument();
    expect(screen.getByTestId('week-bar-chart')).toBeInTheDocument();
  });
});

describe('HrCoverageCard', () => {
  it('覆盖率为 0 时显示 0% 而不是正常值', () => {
    render(<HrCoverageCard summary={{ ...summaryFixture, hr_coverage: 0, avg_hr: null }} loading={false} error={null} onRetry={() => {}} />);
    expect(screen.getByText('0%')).toBeInTheDocument();
    expect(screen.getByText('本范围没有有效心率摘要，覆盖率 0%。')).toBeInTheDocument();
  });

  it('覆盖率为 null 时显示分母缺失，不把 null 当 0', () => {
    render(<HrCoverageCard summary={{ ...summaryFixture, hr_coverage: null, avg_hr: null }} loading={false} error={null} onRetry={() => {}} />);
    expect(screen.getByText('分母缺失')).toBeInTheDocument();
    expect(screen.queryByText('0%')).not.toBeInTheDocument();
  });

  it('正常覆盖率展示活动级摘要口径', () => {
    render(<HrCoverageCard summary={summaryFixture} loading={false} error={null} onRetry={() => {}} />);
    expect(screen.getByText('75%')).toBeInTheDocument();
    expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '75');
    expect(screen.getByText(/不是采样级覆盖率/)).toBeInTheDocument();
  });
});
