/**
 * 分页状态 Hook：只维护 page / pageSize 与翻页动作。
 * 注意：total 由后端返回（契约 Page.total），前端不统计总数。
 */
import { useCallback, useState } from 'react';

export interface PaginationState {
  page: number;
  pageSize: number;
}

export interface UsePaginationResult extends PaginationState {
  setPage: (page: number) => void;
  setPageSize: (pageSize: number) => void;
  next: () => void;
  prev: () => void;
  reset: () => void;
}

export function usePagination(initial: Partial<PaginationState> = {}): UsePaginationResult {
  const initialPage = Math.max(1, initial.page ?? 1);
  const initialPageSize = Math.max(1, initial.pageSize ?? 20);

  const [state, setState] = useState<PaginationState>({
    page: initialPage,
    pageSize: initialPageSize,
  });

  const setPage = useCallback((page: number) => {
    setState((current) => ({ ...current, page: Math.max(1, page) }));
  }, []);

  const setPageSize = useCallback((pageSize: number) => {
    setState((current) => ({ ...current, pageSize: Math.max(1, pageSize), page: 1 }));
  }, []);

  const next = useCallback(() => {
    setState((current) => ({ ...current, page: current.page + 1 }));
  }, []);

  const prev = useCallback(() => {
    setState((current) => ({ ...current, page: Math.max(1, current.page - 1) }));
  }, []);

  const reset = useCallback(() => {
    setState({ page: initialPage, pageSize: initialPageSize });
  }, [initialPage, initialPageSize]);

  return { ...state, setPage, setPageSize, next, prev, reset };
}


