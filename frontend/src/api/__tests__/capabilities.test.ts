import { describe, expect, it } from 'vitest';
import { DISABLED_CAPABILITIES, capabilityReason } from '../capabilities';
import { SETTINGS_ENDPOINTS } from '../../features/settings';

describe('B2 能力矩阵', () => {
  it('登记 2 个仍未实现的 501 端点', () => {
    expect(DISABLED_CAPABILITIES).toHaveLength(2);
  });

  it('已实现端点不得继续登记为 501', () => {
    const implemented = [
      'GET /analysis/pace',
      'GET /analysis/hr',
      'GET /analysis/hr-zones',
      'GET /analysis/structure',
      'GET /analysis/trend',
      'POST /data/import',
      'GET /data/export',
      'GET /data/quality',
      'POST /sources',
      'POST /sources/{id}/test',
      'GET /sources/{id}/capabilities',
      'POST /sources/{id}/sync',
      'GET /sources/{id}/sync-jobs',
      'GET /sources/{id}/logs',
      'POST /agent/conversations',
      'GET /agent/conversations',
      'POST /agent/conversations/{id}/messages',
      'GET /agent/conversations/{id}/messages',
      'GET /agent/messages/{id}/tool-calls',
    ];
    for (const key of implemented) {
      const [method, path] = key.split(' ');
      expect(capabilityReason(method as 'GET' | 'POST', path)).toBe('能力未登记，禁止发起请求');
    }
  });

  it('未实现能力均有明确原因，且不产生成功语义', () => {
    for (const capability of DISABLED_CAPABILITIES) {
      expect(capability.reason.length).toBeGreaterThan(0);
      expect(capabilityReason(capability.method, capability.path)).toBe(capability.reason);
    }
  });

  it('启用 Agent 持久化后，剩余 501 端点均在 OpenAPI 声明', () => {
    const undeclared = DISABLED_CAPABILITIES.filter((capability) => !capability.declaredInOpenApi);
    expect(undeclared).toEqual([]);
  });

  it('真实未实现的数据源写操作仍保留 501', () => {
    for (const key of ['PATCH /sources/{id}', 'DELETE /sources/{id}']) {
      const [method, path] = key.split(' ');
      expect(capabilityReason(method as 'PATCH' | 'DELETE', path)).toContain('501');
    }
  });

  it('settings 只声明 GET/PUT，不再声明 PATCH 与 llm 子路径', () => {
    expect(SETTINGS_ENDPOINTS).toContain('PUT /api/v1/settings');
    expect(SETTINGS_ENDPOINTS).not.toContain('PATCH /api/v1/settings');
    expect(SETTINGS_ENDPOINTS).not.toContain('GET /api/v1/settings/llm');
  });
});
