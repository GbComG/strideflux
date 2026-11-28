/**
 * 统一用户时区来源：Summary 的 IANA timezone。
 *
 * - 直接访问任意页面时都会按需加载一次 Summary；模块级 Promise/cache 供所有页面复用。
 * - Dashboard 已经请求 Summary 时，通过 publishUserTimeZone() 写入缓存，不额外请求。
 * - 缺失或非法时区明确回退 UTC；绝不使用浏览器本地时区。
 */
import { useEffect, useSyncExternalStore } from 'react';
import { getAnalysisSummary } from '../api/analysis';
import { ApiError } from '../api/client';
import { resolveTimeZone, UTC_TIME_ZONE } from '../lib/format';

export interface UserTimeZoneSnapshot {
  status: 'loading' | 'ready' | 'error';
  timeZone: string;
  /** 当前显示是否使用 UTC 回退（来源缺失、非法或读取失败）。 */
  fallback: boolean;
  error: ApiError | null;
}

const initialSnapshot: UserTimeZoneSnapshot = {
  status: 'loading',
  timeZone: UTC_TIME_ZONE,
  fallback: true,
  error: null,
};

let snapshot: UserTimeZoneSnapshot = initialSnapshot;
let inFlight: Promise<UserTimeZoneSnapshot> | null = null;
const listeners = new Set<() => void>();

function emit(next: UserTimeZoneSnapshot): void {
  snapshot = next;
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function getSnapshot(): UserTimeZoneSnapshot {
  return snapshot;
}

/** 供 Dashboard 把已拿到的 Summary timezone 写入共享缓存。 */
export function publishUserTimeZone(rawTimeZone: string | null | undefined): void {
  const resolution = resolveTimeZone(rawTimeZone);
  const next: UserTimeZoneSnapshot = {
    status: 'ready',
    timeZone: resolution.timeZone,
    fallback: resolution.fallback,
    error: null,
  };
  if (
    snapshot.status === next.status &&
    snapshot.timeZone === next.timeZone &&
    snapshot.fallback === next.fallback &&
    snapshot.error === next.error
  ) {
    return;
  }
  emit(next);
}

/** 页面只加载一次 Summary 的 timezone；不等待 Dashboard，也不依赖浏览器本地时区。 */
export function ensureUserTimeZone(): Promise<UserTimeZoneSnapshot> {
  if (snapshot.status === 'ready') return Promise.resolve(snapshot);
  if (inFlight) return inFlight;

  const request = getAnalysisSummary({ range: 'week' })
    .then((summary) => {
      publishUserTimeZone(summary.timezone);
      return snapshot;
    })
    .catch((cause: unknown) => {
      // Dashboard 可能已并发写入有效时区；不能因为时区 bootstrap 失败把它覆盖掉。
      if (snapshot.status === 'ready') return snapshot;
      const next: UserTimeZoneSnapshot = {
        status: 'error',
        timeZone: UTC_TIME_ZONE,
        fallback: true,
        error: ApiError.from(cause),
      };
      emit(next);
      return next;
    })
    .finally(() => {
      inFlight = null;
    });

  inFlight = request;
  return request;
}

export interface UseUserTimeZoneOptions {
  /**
   * Analysis 页自身已经请求 Summary 时关闭 bootstrap 请求，
   * 由页面用 publishUserTimeZone() 写入同一个共享来源，避免重复 GET。
   */
  enabled?: boolean;
}

export function useUserTimeZone(options: UseUserTimeZoneOptions = {}): UserTimeZoneSnapshot {
  const { enabled = true } = options;
  const current = useSyncExternalStore(subscribe, getSnapshot, getSnapshot);

  useEffect(() => {
    if (enabled) void ensureUserTimeZone();
  }, [enabled]);

  return current;
}

/** 测试专用：重置模块级缓存，避免用例互相污染。 */
export function resetUserTimeZoneCache(): void {
  inFlight = null;
  emit(initialSnapshot);
}
