/**
 * system 域接口：健康检查、版本信息。
 * 契约：docs/contracts/openapi.yaml -> /system/health、/system/version
 */
import { request } from './client';
import type { HealthResponse, VersionResponse } from './types';

/** GET /api/v1/system/health —— Dashboard 用来判断"后端是否连接"的唯一依据 */
export function getHealth(options: { signal?: AbortSignal } = {}): Promise<HealthResponse> {
  return request<HealthResponse>('/system/health', {
    signal: options.signal,
    timeoutMs: 5_000,
  });
}

/**
 * GET /api/v1/system/version —— 返回 name/version/api_version/env/python/contract。
 * 契约与后端均已实现（实测 200，见 evidence/phase1/P8_frontend_backend_integration.log）；
 * 页面展示版本信息的入口在系统设置页，Phase 2 接入。
 */
export function getVersion(options: { signal?: AbortSignal } = {}): Promise<VersionResponse> {
  return request<VersionResponse>('/system/version', {
    signal: options.signal,
    timeoutMs: 5_000,
  });
}


