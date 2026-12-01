/** Agent 页：DSH 驱动的三栏工作台。 */
import { Link } from 'react-router-dom';
import PageHeader from '../components/PageHeader';
import Card from '../components/Card';
import AgentWorkspace from '../features/agent/AgentWorkspace';
import { useI18n } from '../i18n';

export default function AgentPage() {
  const { t } = useI18n();
  return (
    <div>
      <PageHeader
        title={t('agentPage.aiTrainingAssistant')}
        description={t('agentPage.askAboutYourOwn')}
      />

      <Card
        title={t('agentPage.agentWorkbench')}
        actions={(
          <Link to="/training-plans" className="text-caption text-accent hover:text-accent-strong">
            {t('trainingPlans.title')}
          </Link>
        )}
        padding="md"
      >
        <AgentWorkspace />
      </Card>
    </div>
  );
}
