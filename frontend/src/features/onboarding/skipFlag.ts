/** 「稍后配置模型」标记：本地即时生效 + 服务端偏好持久化，避免每次启动重复弹向导。 */

export const MODEL_SETUP_SKIPPED_KEY = 'runnerdata.model_setup_skipped';

export function isModelSetupSkippedLocally(): boolean {
  try {
    return window.localStorage.getItem(MODEL_SETUP_SKIPPED_KEY) === '1';
  } catch {
    return false;
  }
}

export function markModelSetupSkippedLocally(): void {
  try {
    window.localStorage.setItem(MODEL_SETUP_SKIPPED_KEY, '1');
  } catch {
    // 本地存储不可用时只依赖服务端偏好，不阻断流程。
  }
}

export function clearModelSetupSkippedLocally(): void {
  try {
    window.localStorage.removeItem(MODEL_SETUP_SKIPPED_KEY);
  } catch {
    // 同上。
  }
}

/** 服务端偏好键（写入 user_settings.preferences_json） */
export const MODEL_SETUP_SKIPPED_PREFERENCE = 'model_setup_skipped';
