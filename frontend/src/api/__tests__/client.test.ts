import { describe, expect, it, vi } from 'vitest';
import { ApiError, request } from '../client';

function fakeErrorResponse(payload: unknown, status = 422): Response {
  return {
    ok: false,
    status,
    statusText: status === 422 ? 'Unprocessable Entity' : 'Not Found',
    text: async () => JSON.stringify(payload),
    headers: { get: () => null },
  } as unknown as Response;
}

async function requestError(payload: unknown): Promise<ApiError> {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(fakeErrorResponse(payload)));
  try {
    await request('/test-error');
    throw new Error('request 应该抛出 ApiError');
  } catch (cause) {
    if (cause instanceof ApiError) return cause;
    throw cause;
  } finally {
    vi.unstubAllGlobals();
  }
}

describe('ApiError 对 FastAPI detail 形状的兼容', () => {
  it('保留 422 数组 detail，且不丢失 code/message/request_id', async () => {
    const detail = [{ loc: ['path', 'activity_id'], msg: 'Input should be a valid integer', type: 'int_parsing' }];
    const error = await requestError({
      code: 'VALIDATION_ERROR',
      message: '参数校验失败',
      detail,
      request_id: 'req-validation',
    });

    expect(error.code).toBe('VALIDATION_ERROR');
    expect(error.message).toBe('参数校验失败');
    expect(error.request_id).toBe('req-validation');
    expect(Array.isArray(error.detail)).toBe(true);
    expect(error.detail).toEqual(detail);
  });

  it('保留普通对象 detail', async () => {
    const detail = { source_id: 1, reason: 'not_implemented' };
    const error = await requestError({
      code: 'NOT_IMPLEMENTED',
      message: '未实现',
      detail,
    });

    expect(error.code).toBe('NOT_IMPLEMENTED');
    expect(error.message).toBe('未实现');
    expect(error.detail).toEqual(detail);
  });

  it('detail 为 null 时保持 null，不包装成原始响应文本', async () => {
    const error = await requestError({
      code: 'NOT_FOUND',
      message: '训练记录不存在',
      detail: null,
    });

    expect(error.code).toBe('NOT_FOUND');
    expect(error.message).toBe('训练记录不存在');
    expect(error.detail).toBeNull();
  });

  it('detail 缺失时安全收敛为 null', async () => {
    const error = await requestError({
      code: 'NOT_FOUND',
      message: '训练记录不存在',
    });

    expect(error.code).toBe('NOT_FOUND');
    expect(error.message).toBe('训练记录不存在');
    expect(error.detail).toBeNull();
  });
});
