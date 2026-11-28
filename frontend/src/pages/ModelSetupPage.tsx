import { useNavigate } from 'react-router-dom';
import PageHeader from '../components/PageHeader';
import Card from '../components/Card';
import StatusBadge from '../components/StatusBadge';
import ModelSetupWizard from '../features/onboarding/ModelSetupWizard';
import {
  clearModelSetupSkippedLocally,
  markModelSetupSkippedLocally,
  MODEL_SETUP_SKIPPED_PREFERENCE,
} from '../features/onboarding/skipFlag';
import { getSettings, updatePreferences } from '../api/settings';
import { useI18n } from '../i18n';

/**
 * 首次初始化引导页。可随时从设置进入，也可从这里直接跳过：
 * 跳过后本地数据、分析、导入等功能照常使用，不再重复弹出。
 */
export default function ModelSetupPage() {
  const { t } = useI18n();
  const navigate = useNavigate();

  const skip = async () => {
    markModelSetupSkippedLocally();
    try {
      const current = await getSettings();
      await updatePreferences({
        ...(current.preferences ?? {}),
        [MODEL_SETUP_SKIPPED_PREFERENCE]: true,
      });
    } catch {
      // 本地标记已生效；服务端偏好写入失败不影响本次跳转。
    }
    navigate('/', { replace: true });
  };

  const done = () => {
    clearModelSetupSkippedLocally();
    navigate('/', { replace: true });
  };

  return (
    <div>
      <PageHeader
        title={t('nav.crumbs.welcome')}
        description={t('modelSetupPage.configureModelServiceAgent')}
        badge={<StatusBadge variant="info">{t('modelSetupPage.wizard')}</StatusBadge>}
      />
      <div className="space-y-5">
        <ModelSetupWizard onDone={done} onSkip={skip} />
        <Card title={t('modelSetupPage.whatStepSends')} description={t('modelSetupPage.networkAccessHappensOnly')}>
          <ul className="list-disc space-y-1 pl-5 text-caption text-ink-secondary">
            <li>{t('modelSetupPage.sentModelServiceYour')}</li>
            <li>{t('modelSetupPage.notSentRawWorkout')}</li>
            <li>{t('modelSetupPage.apiKeyStoredEncrypted')}</li>
            <li>{t('modelSetupPage.everyModelCallSubject')}</li>
          </ul>
        </Card>
      </div>
    </div>
  );
}
