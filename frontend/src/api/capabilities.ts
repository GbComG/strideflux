/**
 * B2 能力矩阵：后端当前明确返回 501 的端点。
 *
 * 不能依赖 OpenAPI 自动推导：其中部分接口未在契约完整声明 501，
 * 因此前端以本表为禁用状态的唯一事实源，不发送伪造请求、不显示成功 Toast。
 * 2026-11-20：pace/hr/hr-zones/structure、/data/import、/data/export、/data/quality 已实现，移出本表。
 * 2026-11-23：POST /sources、/sources/{id}/test、/sources/{id}/capabilities、/sources/{id}/sync 已实现，移出本表。
 * 2026-11-24：Agent 会话、消息和工具审计 API 已实现。
 */
import { translate } from '../i18n';

export type CapabilityStatus = 'unimplemented' | 'readonly';

export interface Capability {
  method: 'GET' | 'POST' | 'PATCH' | 'DELETE';
  path: string;
  status: CapabilityStatus;
  /** 用户可见的禁用原因，必须明确“尚未实现 / 501” */
  reason: string;
  /** 是否在 OpenAPI 中声明了 501；false 时尤其不能依赖契约推导 */
  declaredInOpenApi: boolean;
}

export const DISABLED_CAPABILITIES: readonly Capability[] = [
  { method: 'PATCH', path: '/sources/{id}', status: 'unimplemented', get reason() { return translate('apiCapabilities.patchSourceUnimplemented'); }, declaredInOpenApi: true },
  { method: 'DELETE', path: '/sources/{id}', status: 'unimplemented', get reason() { return translate('apiCapabilities.deleteSourceUnimplemented'); }, declaredInOpenApi: true },
] as const;

export const CAPABILITY_BY_KEY = new Map(
  DISABLED_CAPABILITIES.map((capability) => [
    `${capability.method} ${capability.path}`,
    capability,
  ]),
);

export function findCapability(method: Capability['method'], path: string): Capability | null {
  return CAPABILITY_BY_KEY.get(`${method} ${path}`) ?? null;
}

/** 统一禁用原因；未登记的能力不应被 UI 误判为可用 */
export function capabilityReason(method: Capability['method'], path: string): string {
  return findCapability(method, path)?.reason ?? translate('apiCapabilities.notRegistered');
}

