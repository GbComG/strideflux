/// <reference types="node" />
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

function source(relative: string): string {
  return readFileSync(new URL(relative, import.meta.url), 'utf8');
}

/** 六个历史 useMemo 点：翻译结果参与缓存时必须显式依赖 locale。 */
const MEMO_CASES = [
  {
    file: '../../pages/ActivitiesPage.tsx',
    name: '活动列表表头',
    deps: '[timeZoneState.timeZone, timeZoneReady, locale]',
  },
  {
    file: '../../features/activities/ActivityStreamCard.tsx',
    name: '采样曲线系列名与提示框',
    deps: '[kind, points, palette, locale]',
  },
  {
    file: '../../features/analysis/RollingTrendCard.tsx',
    name: '滚动趋势图例与提示框',
    deps: '[data, locale]',
  },
  {
    file: '../../features/analysis/ThresholdCard.tsx',
    name: '阈值图系列名',
    deps: '[data, locale]',
  },
  {
    file: '../../features/analysis/TrainingLoadCard.tsx',
    name: '训练负荷轴与提示框',
    deps: '[data, locale]',
  },
  {
    file: '../../features/analysis/DistanceDistributionCard.tsx',
    name: '距离分布系列名',
    deps: '[data, t, locale]',
  },
] as const;

describe('useMemo 语言依赖回归', () => {
  it.each(MEMO_CASES)('$name 的缓存依赖包含 locale', ({ file, deps }) => {
    expect(source(file)).toContain(deps);
  });
});

describe('提示状态只保存翻译 key', () => {
  it('ToastItem 保存 messageKey 与 params，并在渲染期翻译', () => {
    const toast = source('../../components/Toast.tsx');
    expect(toast).toContain('messageKey: MessageKey');
    expect(toast).toContain('params?: MessageParams');
    expect(toast).toContain('t(item.messageKey, item.params)');
    expect(toast).not.toContain('message: string');
  });

  it('四类调用点不再把 t() 的成品字符串写入提示状态', () => {
    const callers = [
      '../../features/settings/ProfileBaselineCard.tsx',
      '../../pages/SettingsPage.tsx',
      '../../features/sources/CorosAuthorizationCard.tsx',
    ];
    for (const file of callers) {
      expect(source(file)).not.toContain('push(t(');
    }
    expect(source('../../features/settings/ProfileBaselineCard.tsx')).toContain(
      "push('profileBaselineCard.bodyMetricsBaselinesSaved'",
    );
    expect(source('../../pages/SettingsPage.tsx')).toContain("push('settingsPage.backendConnected'");
    expect(source('../../pages/SettingsPage.tsx')).toContain("push('settingsPage.backendNotConnected'");
  });
});
