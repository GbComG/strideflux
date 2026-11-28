import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import TrainingMemoryCard from '../TrainingMemoryCard';

afterEach(() => vi.unstubAllGlobals());

it('corrects a confirmed fact through the existing decision API and reloads its version', async () => {
  let value = '旧训练背景';
  const mock = vi.fn(async (path: string, options: RequestInit) => {
    if (options.method === 'POST') {
      expect(path).toContain('/agent/memory/fact/11/decision');
      expect(JSON.parse(String(options.body))).toEqual({
        action: 'edit', draft: { fact_key: 'training_background', value: '更正后的背景' },
      });
      value = '更正后的背景';
      return Response.json({});
    }
    return Response.json({ items: [{ id: 11, state: 'confirmed', draft: { fact_key: 'training_background', value } }] });
  });
  vi.stubGlobal('fetch', mock);
  render(<TrainingMemoryCard />);
  expect(await screen.findByText('旧训练背景')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: '更正' }));
  fireEvent.change(screen.getByLabelText('更正训练记忆'), { target: { value: '更正后的背景' } });
  fireEvent.click(screen.getByRole('button', { name: '保存更正' }));
  expect(await screen.findByText('更正后的背景', { selector: 'p' })).toBeVisible();
  expect(screen.queryByText('旧训练背景')).toBeNull();
});
