/**
 * 统一请求封装：BASE_URL、超时、错误归一化。
 * 红线：
 *  - 前端不接触凭证、不直连数据库，只调后端 /api/v1。
 *  - 任何失败都归一化为 {code, message, detail, request_id}，页面只渲染该结构，
 *    不猜测、不补默认业务数值。
 */
import type { ApiErrorPayload } from './types';
import { translate } from '../i18n';

const RAW_BASE_URL = import.meta.env.VITE_API_BASE_URL ?? '/api/v1';

/** 去掉尾部斜杠，保证 /api/v1 + /xxx 拼接稳定 */
export const API_BASE_URL = RAW_BASE_URL.replace(/\/+$/, '');

/** 错误归一化后的前端异常类型（字段与契约 Error 对齐） */
export class ApiError extends Error {
  readonly code: string;
  /** 后端真实 detail 形状可能是数组、对象、null 或缺失；调用方不得假定为对象。 */
  readonly detail: unknown;
  readonly request_id: string;
  readonly http_status: number;
  /** 是否为网络层/超时失败（此时没有后端响应，不会有 request_id） */
  readonly network: boolean;

  constructor(shape: {
    code: string;
    message: string;
    detail?: unknown;
    request_id?: string;
    http_status?: number;
    network?: boolean;
  }) {
    super(shape.message);
    this.name = 'ApiError';
    this.code = shape.code;
    this.detail = shape.detail ?? null;
    this.request_id = shape.request_id ?? '';
    this.http_status = shape.http_status ?? 0;
    this.network = shape.network ?? false;
  }

  /** 任意异常 -> ApiError（未知异常也带上可展示信息，不透出堆栈） */
  static from(cause: unknown): ApiError {
    if (cause instanceof ApiError) return cause;
    if (cause instanceof Error) {
      return new ApiError({
        code: 'CLIENT_ERROR',
        message: cause.message || translate('apiClient.requestFailed'),
        network: true,
      });
    }
    return new ApiError({ code: 'CLIENT_ERROR', message: translate('apiClient.requestFailed'), network: true });
  }
}

/** 后端返回的错误体可能是任意结构，安全收敛为 Error 契约 */
function pickErrorPayload(raw: unknown): ApiErrorPayload | null {
  if (typeof raw !== 'object' || raw === null) return null;
  const record = raw as Record<string, unknown>;
  const code = typeof record.code === 'string' ? record.code : '';
  const message = typeof record.message === 'string' ? record.message : '';
  if (!code && !message) return null;
  return {
    code: code || 'UNKNOWN_ERROR',
    message: message || translate('apiClient.unknownBackendError'),
    // 保留 FastAPI 422 的数组、404/501 的对象或 null；不在这里做形状断言。
    detail: Object.prototype.hasOwnProperty.call(record, 'detail') ? record.detail : null,
    request_id: typeof record.request_id === 'string' ? record.request_id : '',
  };
}

export async function toApiError(response: Response): Promise<ApiError> {
  let payload: ApiErrorPayload | null = null;
  let rawText = '';
  try {
    const text = await response.text();
    rawText = text;
    if (text) {
      try {
        payload = pickErrorPayload(JSON.parse(text) as unknown);
      } catch {
        // 非 JSON（例如开发代理的 HTML 错误页）：保留原文摘要到 detail，供排查使用
        payload = {
          code: `HTTP_${response.status}`,
          message: translate('apiClient.requestFailedHttp', { status: response.status, statusText: response.statusText || '' }).trim(),
          detail: { raw: text.slice(0, 300) },
        };
      }
    }
  } catch {
    payload = null;
  }

  return new ApiError({
    code: payload?.code ?? `HTTP_${response.status}`,
    message:
      payload?.message ||
      translate('apiClient.requestFailedHttp', { status: response.status, statusText: response.statusText || '' }).trim(),
    // payload 存在时保留其 detail（包括 null）；只有整体无法解析为 Error 结构时才放原始文本。
    detail: payload ? payload.detail : rawText ? { raw: rawText.slice(0, 300) } : null,
    request_id: payload?.request_id ?? response.headers.get('x-request-id') ?? '',
    http_status: response.status,
  });
}

export interface RequestOptions {
  method?: 'GET' | 'POST' | 'PATCH' | 'PUT' | 'DELETE';
  body?: unknown;
  signal?: AbortSignal;
  timeoutMs?: number;
}

const DEFAULT_TIMEOUT_MS = 10_000;

/** 发请求并解析 JSON；失败统一抛 ApiError */
export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), timeoutMs);

  if (options.signal) {
    if (options.signal.aborted) controller.abort();
    else options.signal.addEventListener('abort', () => controller.abort(), { once: true });
  }

  const url = `${API_BASE_URL}${path.startsWith('/') ? path : `/${path}`}`;
  const hasBody = options.body !== undefined;

  try {
    const response = await fetch(url, {
      method: options.method ?? 'GET',
      headers: hasBody
        ? { Accept: 'application/json', 'Content-Type': 'application/json' }
        : { Accept: 'application/json' },
      body: hasBody ? JSON.stringify(options.body) : undefined,
      signal: controller.signal,
    });

    if (!response.ok) throw await toApiError(response);
    if (response.status === 204) return undefined as T;
    return (await response.json()) as T;
  } catch (cause) {
    if (cause instanceof ApiError) throw cause;
    if (cause instanceof DOMException && cause.name === 'AbortError') {
      throw new ApiError({
        code: 'REQUEST_TIMEOUT',
        message: translate('apiClient.requestTimeout', { timeoutMs, url }),
        network: true,
      });
    }
    throw new ApiError({
      code: 'NETWORK_ERROR',
      message: translate('apiClient.backendUnreachable', { url }),
      network: true,
    });
  } finally {
    window.clearTimeout(timer);
  }
}

/** 供页面展示的 API 基地址（不含凭证） */
export function getApiBaseUrl(): string {
  return API_BASE_URL;
}

/**
 * multipart/form-data 提交（文件上传专用）。
 * 不设置 Content-Type：由浏览器自动附带 boundary，手写会破坏分隔符。
 * 超时默认放宽到 30s（解析与预览比普通查询慢）。
 */
export async function requestForm<T>(
  path: string,
  form: FormData,
  options: { method?: 'POST'; timeoutMs?: number; signal?: AbortSignal } = {},
): Promise<T> {
  const timeoutMs = options.timeoutMs ?? 30_000;
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), timeoutMs);

  if (options.signal) {
    if (options.signal.aborted) controller.abort();
    else options.signal.addEventListener('abort', () => controller.abort(), { once: true });
  }

  const url = `${API_BASE_URL}${path.startsWith('/') ? path : `/${path}`}`;

  try {
    const response = await fetch(url, {
      method: options.method ?? 'POST',
      headers: { Accept: 'application/json' },
      body: form,
      signal: controller.signal,
    });

    if (!response.ok) throw await toApiError(response);
    if (response.status === 204) return undefined as T;
    return (await response.json()) as T;
  } catch (cause) {
    if (cause instanceof ApiError) throw cause;
    if (cause instanceof DOMException && cause.name === 'AbortError') {
      throw new ApiError({
        code: 'REQUEST_TIMEOUT',
        message: translate('apiClient.uploadTimeout', { timeoutMs, url }),
        network: true,
      });
    }
    throw new ApiError({
      code: 'NETWORK_ERROR',
      message: translate('apiClient.backendUnreachable', { url }),
      network: true,
    });
  } finally {
    window.clearTimeout(timer);
  }
}


