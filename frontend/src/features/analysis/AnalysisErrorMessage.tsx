import type { ApiError } from '../../api/client';
import ErrorPanel from '../../components/ErrorPanel';
import { useI18n } from '../../i18n';

export interface AnalysisErrorMessageProps {
  error: ApiError | null;
  onRetry?: () => void;
  title?: string;
}

/**
 * 分析/数据面板统一失败态：收敛后的错误码与消息，不直接展示原始 FastAPI detail。
 * 视觉与文案委托给全站统一的 ErrorPanel（已知前端错误码按当前语言显示，后端原始 message 原样保留）。
 */
export default function AnalysisErrorMessage({ error, onRetry, title }: AnalysisErrorMessageProps) {
  const { t } = useI18n();
  if (!error) return null;
  return <ErrorPanel compact title={title ?? t('analysisErrorMessage.requestFailed')} error={error} onRetry={onRetry} showRequestId={false} />;
}
