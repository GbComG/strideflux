/**
 * 业务域：AI 训练助手（agent）
 * 支持持久会话、消息历史与工具审计，也提供单轮只读问答。
 */
export const AGENT_DOMAIN = 'agent' as const;
export const AGENT_IMPLEMENTED_IN = 'Phase 2' as const;

/** 已接入的端点 */
export const AGENT_ENDPOINTS = [
  'POST /api/v1/agent/chat',
  'GET /api/v1/agent/tools',
  'POST /api/v1/agent/conversations',
  'GET /api/v1/agent/conversations',
  'GET /api/v1/agent/conversations/{conversation_id}/messages',
  'POST /api/v1/agent/conversations/{conversation_id}/messages',
  'GET /api/v1/agent/messages/{message_id}/tool-calls',
] as const;

export type AgentEndpoint = (typeof AGENT_ENDPOINTS)[number];


