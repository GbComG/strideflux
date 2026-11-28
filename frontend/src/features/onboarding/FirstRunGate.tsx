import { useEffect } from 'react';
import type { ReactNode } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { useApi } from '../../hooks/useApi';
import { getSettings } from '../../api/settings';
import { isModelSetupSkippedLocally, MODEL_SETUP_SKIPPED_PREFERENCE } from './skipFlag';

const WELCOME_PATH = '/welcome';

/**
 * 首次启动引导：仅在「没有可用模型配置、且用户没有跳过」时跳转到向导。
 * 只做一次跳转判断，不阻断任何本地页面（用户跳过或配置完成后不再触发）。
 */
export default function FirstRunGate({ children }: { children: ReactNode }) {
  const { data, loading } = useApi(() => getSettings(), []);
  const location = useLocation();
  const navigate = useNavigate();

  useEffect(() => {
    if (loading || !data) return;
    if (location.pathname === WELCOME_PATH || location.pathname === '/about') return;
    if (data.llm.api_key_configured || data.llm.has_model_profiles) return;
    if (isModelSetupSkippedLocally()) return;
    if (data.preferences?.[MODEL_SETUP_SKIPPED_PREFERENCE] === true) return;
    navigate(WELCOME_PATH, { replace: true });
  }, [loading, data, location.pathname, navigate]);

  return <>{children}</>;
}
