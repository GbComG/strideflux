import PageHeader from '../components/PageHeader';
import Card from '../components/Card';
import EmptyState from '../components/EmptyState';
import StatusBadge from '../components/StatusBadge';
import ImportPanel from '../features/data/ImportPanel';
import { useI18n, translate } from '../i18n';

interface DataSection {
  title: string;
  description: string;
  endpoint: string;
}

/** 数据管理其余区块（docs/05 §5）；导入区已由 ImportPanel 真实实现（P2-T1） */
function getSections(): DataSection[] {
  return [
    {
      title: translate('dataPage.qualityTitle'),
      description: translate('dataPage.qualityDesc'),
      endpoint: translate('dataPage.qualityEndpoint'),
    },
    {
      title: translate('dataPage.duplicatesTitle'),
      description: translate('dataPage.duplicatesDesc'),
      endpoint: translate('dataPage.duplicatesEndpoint'),
    },
    {
      title: translate('dataPage.exportTitle'),
      description: translate('dataPage.exportDesc'),
      endpoint: translate('dataPage.exportEndpoint'),
    },
  ];
}

export default function DataPage() {
  const { t } = useI18n();
  return (
    <div>
      <PageHeader
        title={t('dataPage.dataManagement')}
        description={t('dataPage.importExportDataQuality')}
        badge={<StatusBadge variant="neutral">{t('dataPage.phase2Progress')}</StatusBadge>}
      />

      <div className="space-y-4">
        <ImportPanel />

        <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
          {getSections().map((section) => (
            <Card key={section.title} title={section.title} description={section.description}>
              <EmptyState
                title={t('dataPage.featureNotConnectedYet')}
                description={t('dataPage.builtPhase2Task')}
                hint={section.endpoint}
                compact
              />
            </Card>
          ))}
        </div>
      </div>
    </div>
  );
}


