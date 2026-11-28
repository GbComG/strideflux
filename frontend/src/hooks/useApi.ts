/**
 * 最小数据获取 Hook：加载 / 成功 / 失败三态 + reload。
 * 约定：
 *  - fetcher 通过 ref 持有，避免调用方内联箭头函数每渲染触发重复请求；
 *  - 依赖由调用方以 deps 声明（分页、筛选、路由参数）；
 *  - 所有失败统一为 ApiError，页面据此展示 code / message / request_id。
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import type { DependencyList } from 'react';
import { ApiError } from '../api/client';

export interface UseApiResult<T> {
  data: T | null;
  error: ApiError | null;
  loading: boolean;
  reload: () => void;
}

export function useApi<T>(
  fetcher: () => Promise<T>,
  deps: DependencyList = [],
): UseApiResult<T> {
  const fetcherRef = useRef(fetcher);
  fetcherRef.current = fetcher;

  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [loading, setLoading] = useState(true);
  const [nonce, setNonce] = useState(0);

  const reload = useCallback(() => setNonce((value) => value + 1), []);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);

    fetcherRef
      .current()
      .then((result) => {
        if (cancelled) return;
        setData(result);
        setLoading(false);
      })
      .catch((cause: unknown) => {
        if (cancelled) return;
        setError(ApiError.from(cause));
        setLoading(false);
      });

    return () => {
      cancelled = true;
    };
    // 依赖由调用方声明；nonce 用于手动 reload。
  }, [...deps, nonce]);

  return { data, error, loading, reload };
}


