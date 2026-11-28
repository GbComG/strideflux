/**
 * 导入与质量：预览 + 执行入库均可用；数据导出支持 CSV / JSON；
 * 数据质量（/data/quality）只读返回计数，空库时走空态。
 */
import { useState } from 'react';

import Card from '../components/Card';
import PageHeader from '../components/PageHeader';
import StatusBadge from '../components/StatusBadge';
import ImportPanel from '../features/data/ImportPanel';
import QualityReportCard from '../features/data/QualityReportCard';
import { downloadExport, getDataQuality, type QualityReport } from '../api/data';
import { useApi } from '../hooks/useApi';
import { useI18n } from '../i18n';

export default function DataImportPage() {
  const { t } = useI18n();
  const [exporting, setExporting] = useState<'' | 'csv' | 'json'>('');
  const [exportMessage, setExportMessage] = useState('');
  const [exportFailed, setExportFailed] = useState(false);
  const qualityState = useApi<QualityReport>(() => getDataQuality(), []);

  const handleExport = async (format: 'csv' | 'json') => {
    setExporting(format);
    setExportMessage('');
    setExportFailed(false);
    try {
      await downloadExport(format);
      setExportMessage(t('dataImportPage.exportedCheckYourBrowser', { v1: format.toUpperCase() }));
    } catch (cause) {
      setExportFailed(true);
      setExportMessage(cause instanceof Error ? cause.message : t('dataImportPage.exportFailed'));
    } finally {
      setExporting('');
    }
  };

  return (
    <div>
      <PageHeader
        title={t('dataLayout.tabImport')}
        description={t('dataImportPage.importPreviewFieldsIssues')}
        badge={<StatusBadge variant="info">{t('dataImportPage.importExportQualityAll')}</StatusBadge>}
      />

      <div className="space-y-4">
        <ImportPanel onImported={() => qualityState.reload()} />

        <Card title={t('dataImportPage.dataExport')} description={t('dataImportPage.exportedCsvHeadersMatch')}>
          <div className="flex flex-wrap items-center gap-3">
            <button
              type="button"
              className="rounded-control bg-accent px-4 py-2 text-body font-medium text-on-accent disabled:cursor-not-allowed disabled:opacity-50"
              disabled={exporting !== ''}
              onClick={() => void handleExport('csv')}
            >
              {exporting === 'csv' ? t('dataImportPage.exporting') : t('dataImportPage.exportCsv')}
            </button>
            <button
              type="button"
              className="rounded-control border border-line bg-surface px-4 py-2 text-body text-ink disabled:cursor-not-allowed disabled:opacity-50"
              disabled={exporting !== ''}
              onClick={() => void handleExport('json')}
            >
              {exporting === 'json' ? t('dataImportPage.exporting') : t('dataImportPage.exportJson')}
            </button>
            <p className="text-caption text-ink-secondary">{t('dataImportPage.simulatedDataExcludedDefault')}</p>
          </div>
          {exportMessage ? (
            <p className={`mt-3 text-caption ${exportFailed ? 'text-danger' : 'text-ink-secondary'}`}>
              {exportMessage}
            </p>
          ) : null}
        </Card>

        <QualityReportCard
          data={qualityState.loading || qualityState.error ? null : qualityState.data}
          loading={qualityState.loading}
          error={qualityState.error}
          onRetry={qualityState.reload}
        />
      </div>
    </div>
  );
}
