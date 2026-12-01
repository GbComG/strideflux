import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import MarkdownReport from '../MarkdownReport';

describe('MarkdownReport', () => {
  it('渲染标题、加粗、列表与 GFM 表格（不显示原始符号）', () => {
    const text = [
      '## 本周总结',
      '',
      '**结论**：强度偏高。',
      '',
      '- 周一 力量',
      '- 周二 质量课',
      '',
      '| 指标 | 本周 |',
      '|---|---|',
      '| 距离 | 56.35 km |',
      '| 负荷 | 476.49 AU |',
    ].join('\n');

    const { container } = render(<MarkdownReport text={text} />);

    expect(screen.getByRole('heading', { level: 2 }).textContent).toBe('本周总结');
    expect(screen.getByText('结论').tagName).toBe('STRONG');
    expect(screen.getAllByRole('listitem')).toHaveLength(2);
    expect(screen.getByRole('table')).toBeTruthy();
    expect(screen.getByText('56.35 km')).toBeTruthy();
    expect(container.textContent).not.toContain('|');
    expect(container.textContent).not.toContain('**');
  });

  it('行内代码用等宽标签，代码块独立渲染，链接安全打开', () => {
    const text = ['用 `training_load` 取数。', '', '```', 'x = 1', '```', '', '[详情](https://example.com)'].join('\n');
    render(<MarkdownReport text={text} />);
    expect(screen.getByText('training_load').tagName).toBe('CODE');
    expect(screen.getByText('x = 1').tagName).toBe('CODE');
    const link = screen.getByRole('link', { name: '详情' });
    expect(link.getAttribute('rel')).toContain('noopener');
  });

  it('不做原始 HTML 注入：脚本不会进入 DOM', () => {
    const { container } = render(<MarkdownReport text={'<script>alert(1)</script>'} />);
    expect(container.querySelector('script')).toBeNull();
    expect(container.textContent).not.toContain('alert(1)');
  });
});
