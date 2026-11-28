/**
 * 错误文案本地化：已知前端错误码（client.ts 生成）用当前语言文案；
 * 其余（后端返回的业务错误）保持后端原始 message，不翻译、不改写。
 * 原始 code / request_id 始终保留作为诊断信息。
 */
import { translate } from '../i18n';
import type { MessageKey } from '../i18n';

const KNOWN_CODES: Record<string, MessageKey> = {
  CLIENT_ERROR: 'errors.known.CLIENT_ERROR',
  NETWORK_ERROR: 'errors.known.NETWORK_ERROR',
  REQUEST_TIMEOUT: 'errors.known.REQUEST_TIMEOUT',
  AGENT_SSE_UNAVAILABLE: 'errors.known.AGENT_SSE_UNAVAILABLE',
};

export interface ErrorLike {
  code: string;
  message: string;
  request_id?: string | null;
}

/** 面向用户的主文案。已知前端错误码 → 本地化；否则 → 原始 message。 */
export function localizedErrorMessage(error: ErrorLike): string {
  const key = KNOWN_CODES[error.code];
  return key ? translate(key) : error.message;
}

/** 是否为前端可本地化的已知错误码（此时原始 message 作为诊断显示）。 */
export function isKnownClientError(error: ErrorLike): boolean {
  return Boolean(KNOWN_CODES[error.code]);
}
