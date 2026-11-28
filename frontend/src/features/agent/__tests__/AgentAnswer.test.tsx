import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import AgentAnswer from '../AgentAnswer';

describe('AgentAnswer 受限 Markdown 渲染', () => {
  it('渲染段落、加粗与列表', () => {
    render(<AgentAnswer content={'结论：近 30 天跑了 **175.11 km**。\n\n- 34 次跑步\n- 平均配速 04:45/km'} />);
    expect(screen.getByText('175.11 km')).toBeInTheDocument();
    expect(screen.getByText('34 次跑步')).toBeInTheDocument();
    expect(screen.getByText('平均配速 04:45/km')).toBeInTheDocument();
  });

  it('渲染表格且不把 HTML 当标记执行', () => {
    render(
      <AgentAnswer
        content={'| 周次 | 距离 |\n| --- | --- |\n| W40 | 21.02 km |\n\n<img src=x onerror=alert(1)> 文本'}
      />,
    );
    expect(screen.getByRole('columnheader', { name: '周次' })).toBeInTheDocument();
    expect(screen.getByRole('cell', { name: '21.02 km' })).toBeInTheDocument();
    expect(screen.getByText('<img src=x onerror=alert(1)> 文本')).toBeInTheDocument();
  });

  it('支持二级标题与行内代码', () => {
    render(<AgentAnswer content={'## 关键变化\n\n使用了 `stats_compute` 工具。'} />);
    expect(screen.getByText('关键变化')).toBeInTheDocument();
    expect(screen.getByText('stats_compute')).toBeInTheDocument();
  });
});
