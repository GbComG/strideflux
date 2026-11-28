import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import StatCard from '../StatCard';

describe('StatCard', () => {
  it('null 显示 —，不显示 0', () => {
    render(<StatCard label="平均心率" value={null} unit="bpm" />);
    expect(screen.getByLabelText('平均心率 — bpm')).toHaveTextContent('—');
    expect(screen.queryByText('0')).not.toBeInTheDocument();
  });

  it('真实 0 只在后端确实返回 0 时显示', () => {
    render(<StatCard label="训练次数" value={0} unit="次" />);
    expect(screen.getByLabelText('训练次数 0 次')).toHaveTextContent('0');
  });
});
