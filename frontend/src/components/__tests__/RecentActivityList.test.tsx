import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import RecentActivityList from '../RecentActivityList';
import { activitiesFixture } from '../../test/fixtures';

describe('RecentActivityList', () => {
  it('只渲染接口实际返回的活动', () => {
    render(
      <MemoryRouter>
        <RecentActivityList
          activities={activitiesFixture.items}
          loading={false}
          error={null}
          timeZone="Asia/Tokyo"
          onRetry={() => {}}
        />
      </MemoryRouter>,
    );
    expect(screen.getByText('晨跑')).toBeInTheDocument();
    expect(screen.getByText('节奏跑')).toBeInTheDocument();
    expect(screen.getByText('5.00')).toBeInTheDocument();
    expect(screen.getByText('8.00')).toBeInTheDocument();
    expect(screen.getByText('COROS')).toBeInTheDocument();
    expect(screen.getByText('手动')).toBeInTheDocument();
  });

  it('缺失心率显示 —，不显示 0', () => {
    render(
      <MemoryRouter>
        <RecentActivityList
          activities={[activitiesFixture.items[1]!]}
          loading={false}
          error={null}
          timeZone="Asia/Tokyo"
          onRetry={() => {}}
        />
      </MemoryRouter>,
    );
    expect(screen.getAllByText('—').length).toBeGreaterThan(0);
    expect(screen.queryByText('0')).not.toBeInTheDocument();
  });
});
