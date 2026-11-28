import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { ImportPreview, ImportResult } from '../../../api/data';

const mocks = vi.hoisted(() => ({
  previewImport: vi.fn(),
  executeImport: vi.fn(),
}));

vi.mock('../../../api/data', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../api/data')>();
  return {
    ...actual,
    previewImport: mocks.previewImport,
    executeImport: mocks.executeImport,
  };
});

import ImportPanel from '../ImportPanel';

const previewFixture: ImportPreview = {
  detected_format: 'csv',
  encoding: 'utf-8',
  total_rows: 39,
  mapping: {
    started_at: '日期',
    activity_type: '活动类型',
    distance_m: '距离',
    duration_s: '时间',
    avg_hr: '平均心率',
    max_hr: '最大心率',
    title: '标题',
  },
  sample_rows: [
    {
      日期: '2026-11-18 06:30:00',
      活动类型: '跑步',
      距离: '2,320',
      时间: '00:12:00',
      平均心率: '150',
      最大心率: '170',
      标题: '晨跑',
      备注: 'Garmin',
    },
    {
      日期: '2026-11-17 07:00:00',
      活动类型: '跑步',
      距离: '5,000',
      时间: '00:28:00',
      平均心率: '148',
      最大心率: '166',
      标题: '轻松跑',
      备注: 'Garmin',
    },
  ],
  issues: [
    { row: 0, field: 'distance_m', level: 'info', message: '距离按「米」换算（用户确认）' },
  ],
};

const resultFixture: ImportResult = {
  sync_job_id: 12,
  status: 'completed',
  total: 39,
  created: 39,
  merged: 0,
  skipped: 0,
  failed: 0,
  errors: [],
};

function renderPanel(onImported?: (result: ImportResult) => void) {
  return render(
    <MemoryRouter>
      <ImportPanel onImported={onImported} />
    </MemoryRouter>,
  );
}

function selectFile(name = 'new_Garmin.csv') {
  const file = new File(['活动类型,日期,距离,时间'], name, { type: 'text/csv' });
  fireEvent.change(screen.getByLabelText(/文件（CSV/), { target: { files: [file] } });
  return file;
}

async function previewWithUnit(unit = 'm') {
  selectFile();
  fireEvent.change(screen.getByLabelText('距离单位（必须确认）'), { target: { value: unit } });
  fireEvent.click(screen.getByRole('button', { name: '解析并预览' }));
  await screen.findByText('共 39 行 · CSV · 编码 utf-8');
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.previewImport.mockResolvedValue(previewFixture);
  mocks.executeImport.mockResolvedValue(resultFixture);
});

describe('ImportPanel 真实导入链路', () => {
  it('上传文件后预览、展示映射统计，并在确认后按预览快照执行入库', async () => {
    const onImported = vi.fn();
    renderPanel(onImported);

    await previewWithUnit('m');

    expect(mocks.previewImport).toHaveBeenCalledTimes(1);
    expect(mocks.previewImport.mock.calls[0][0]).toMatchObject({
      mapping: { fields: {}, units: { distance: 'm' } },
    });
    expect(screen.getByText('7/9')).toBeInTheDocument();
    expect(screen.getByText(/未映射字段（将作为平台独有字段保留）：备注/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '执行入库' }));

    expect(await screen.findByText(/新建 39 · 更新\/合并 0 · 跳过 0 · 失败 0/)).toBeInTheDocument();
    expect(mocks.executeImport).toHaveBeenCalledTimes(1);
    expect(mocks.executeImport.mock.calls[0][0]).toMatchObject({
      mapping: {
        fields: previewFixture.mapping,
        units: { distance: 'm' },
      },
    });
    expect(onImported).toHaveBeenCalledWith(resultFixture);
    expect(screen.getByRole('link', { name: '查看训练记录 →' })).toHaveAttribute(
      'href',
      '/activities',
    );
  });

  it('预览后修改单位会使预览过期，并禁止再次执行入库', async () => {
    renderPanel();
    await previewWithUnit('m');

    fireEvent.change(screen.getByLabelText('距离单位（必须确认）'), { target: { value: 'km' } });

    expect(
      screen.getByText(/映射、单位、时区或文件格式已修改，当前预览不再对应当前设置/),
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '执行入库' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: '执行入库' }));
    expect(mocks.executeImport).not.toHaveBeenCalled();
  });

  it('不支持的文件格式明确提示且不发起预览', async () => {
    renderPanel();
    selectFile('new_Garmin.txt');

    expect(screen.getByText('仅支持 CSV 或 JSON 文件，请重新选择。')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '解析并预览' })).toBeDisabled();
    expect(mocks.previewImport).not.toHaveBeenCalled();
  });

  it('执行中连续点击只提交一次，结果错误逐行展示后端 message', async () => {
    mocks.executeImport.mockResolvedValue({
      ...resultFixture,
      created: 37,
      skipped: 1,
      failed: 1,
      errors: [{ row: 39, message: '距离值无法换算：abc' }],
    });
    renderPanel();
    await previewWithUnit('m');

    const button = screen.getByRole('button', { name: '执行入库' });
    fireEvent.click(button);
    fireEvent.click(button);

    expect(await screen.findByText('第 39 行 · 距离值无法换算：abc')).toBeInTheDocument();
    expect(mocks.executeImport).toHaveBeenCalledTimes(1);
  });
});
