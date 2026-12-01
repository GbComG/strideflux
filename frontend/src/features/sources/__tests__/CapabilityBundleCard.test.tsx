import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../../api/client';
import CapabilityBundleCard from '../CapabilityBundleCard';

const getCapabilityGrants = vi.fn();
const grantCapabilityBundle = vi.fn();
const revokeCapabilityBundle = vi.fn();

vi.mock('../../../api/capabilityGrants', () => ({
  getCapabilityGrants: (...args: unknown[]) => getCapabilityGrants(...args),
  grantCapabilityBundle: (...args: unknown[]) => grantCapabilityBundle(...args),
  revokeCapabilityBundle: (...args: unknown[]) => revokeCapabilityBundle(...args),
}));

function report(grantedCount: number, changed = 0) {
  return {
    version: 1,
    providers: {
      garmin: {
        granted: grantedCount > 0,
        granted_at: grantedCount > 0 ? '2026-11-29T18:40:00' : null,
        granted_count: grantedCount,
        pending_count: 0,
        changed_count: changed,
        tools: [
          { tool: 'get_activities_by_date', category: 'activities', status: grantedCount > 0 ? 'granted' : 'not_granted', schema_hash: 'a', observed_schema_hash: 'a', granted_at: null },
          { tool: 'get_sleep_data', category: 'sleep', status: changed > 0 ? 'schema_changed' : 'pending_schema', schema_hash: 'b', observed_schema_hash: 'c', granted_at: null },
        ],
      },
    },
    totals: { tools: 2, granted: grantedCount, pending: 0, changed },
  };
}

beforeEach(() => {
  getCapabilityGrants.mockReset();
  grantCapabilityBundle.mockReset();
  revokeCapabilityBundle.mockReset();
});

describe('CapabilityBundleCard', () => {
  it('展示覆盖率并在点击后一键授权', async () => {
    getCapabilityGrants.mockResolvedValue(report(0));
    grantCapabilityBundle.mockResolvedValue(report(2));

    render(<CapabilityBundleCard />);
    await waitFor(() => expect(screen.getByText('已覆盖 0/2')).toBeTruthy());

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: '授权日常数据与分析功能' }));
    });

    await waitFor(() => expect(screen.getByText('已覆盖 2/2')).toBeTruthy());
    expect(grantCapabilityBundle).toHaveBeenCalledTimes(1);
  });

  it('撤销按钮在已授权时可用，并调用撤销接口', async () => {
    getCapabilityGrants.mockResolvedValue(report(2));
    revokeCapabilityBundle.mockResolvedValue(report(0));

    render(<CapabilityBundleCard />);
    await waitFor(() => expect(screen.getByText('已覆盖 2/2')).toBeTruthy());

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: '撤销全部日常只读授权' }));
    });
    expect(revokeCapabilityBundle).toHaveBeenCalled();
  });

  it('展开后能看到每个工具的状态（含 Schema 变化提示）', async () => {
    getCapabilityGrants.mockResolvedValue(report(1, 1));
    render(<CapabilityBundleCard />);
    await waitFor(() => expect(screen.getByText('已覆盖 1/2')).toBeTruthy());

    fireEvent.click(screen.getByRole('button', { name: '查看授权范围' }));
    expect(screen.getByText('get_activities_by_date')).toBeTruthy();
    expect(screen.getAllByText('Schema 已变化').length).toBeGreaterThan(0);
  });

  it('接口失败时展示错误码而不是空白', async () => {
    getCapabilityGrants.mockRejectedValue(new ApiError({ code: 'INTERNAL_ERROR', message: 'boom' }));
    render(<CapabilityBundleCard />);
    await waitFor(() => expect(screen.getByRole('alert')).toBeTruthy());
    expect(screen.getByRole('alert').textContent).toContain('INTERNAL_ERROR');
  });
});
