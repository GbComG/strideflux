/**
 * 数据管理 · 导入面板（P2-T1 预览 + P2-T3 执行）
 *
 * 职责边界：只做"选文件 → 选单位 → 改映射 → 看预览 → 主动确认入库"的交互；
 * 解析、换算、问题判定、去重全部在后端完成，前端不重复实现。
 * 预览接口只读；只有用户点击「执行入库」才会调用 /data/import 写入训练记录。
 */
import { useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';

import Card from '../../components/Card';
import { useI18n, translate } from '../../i18n';
import { ApiError } from '../../api/client';
import {
  CANONICAL_FIELDS,
  executeImport,
  headersOf,
  previewImport,
  type CanonicalFieldKey,
  type DistanceUnit,
  type ImportIssue,
  type ImportPreview,
  type ImportResult,
} from '../../api/data';
import {
  deleteTemplate,
  loadTemplates,
  saveTemplate,
  signatureOf,
  type ImportTemplate,
} from './importTemplates';
import {
  formatDecimal,
  summarizeErrorDetail,
} from '../../lib/format';

const LEVEL_STYLES: Record<ImportIssue['level'], string> = {
  error: 'bg-danger-soft text-danger',
  warning: 'bg-warning-soft text-warning',
  info: 'bg-neutral-soft text-ink-secondary',
};

function levelLabels(): Record<ImportIssue['level'], string> {
  return {
    error: translate('importPanel.levelError'),
    warning: translate('importPanel.levelWarning'),
    info: translate('importPanel.levelNote'),
  };
}

function unitOptions(): Array<{ value: '' | DistanceUnit; label: string }> {
  return [
    { value: '', label: translate('importPanel.unitUnconfirmed') },
    { value: 'm', label: translate('importPanel.unitMeters') },
    { value: 'km', label: translate('importPanel.unitKilometers') },
    { value: 'mi', label: translate('importPanel.unitMiles') },
  ];
}

const MAX_FILE_BYTES = 10 * 1024 * 1024;

function fileExtension(name: string): string {
  const index = name.lastIndexOf('.');
  return index >= 0 ? name.slice(index + 1).toLowerCase() : '';
}

interface ImportPanelProps {
  /** 执行成功后通知页面刷新数据质量等派生视图；不替代活动列表自身的重新取数。 */
  onImported?: (result: ImportResult) => void;
}

export default function ImportPanel({ onImported }: ImportPanelProps = {}) {
  const { t } = useI18n();
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [format, setFormat] = useState<'auto' | 'csv' | 'json'>('auto');
  const [distanceUnit, setDistanceUnit] = useState<'' | DistanceUnit>('');
  const [tzOffset, setTzOffset] = useState('');
  const [overrides, setOverrides] = useState<Record<string, string>>({});
  const [preview, setPreview] = useState<ImportPreview | null>(null);
  const [previewUnit, setPreviewUnit] = useState<'' | DistanceUnit>('');
  const [previewTzOffset, setPreviewTzOffset] = useState('');
  const [previewFormat, setPreviewFormat] = useState<'auto' | 'csv' | 'json'>('auto');
  const [error, setError] = useState<ApiError | null>(null);
  const [loading, setLoading] = useState(false);
  const [templateName, setTemplateName] = useState('');
  const [templates, setTemplates] = useState<ImportTemplate[]>(() => loadTemplates());
  const [templateNotice, setTemplateNotice] = useState('');
  const [executing, setExecuting] = useState(false);
  const executingRef = useRef(false);
  const previewSeqRef = useRef(0);
  const executeSeqRef = useRef(0);
  const [result, setResult] = useState<ImportResult | null>(null);
  const [executeError, setExecuteError] = useState<ApiError | null>(null);

  const headers = useMemo(() => (preview ? headersOf(preview) : []), [preview]);
  const currentSignature = headers.length ? signatureOf(headers) : '';
  // UI 口径 A（2026-11-16 决策）：距离单位未确认时不做任何换算，只把该列标为“单位未确认 · 原始值”。
  const distanceHeader = preview?.mapping['distance_m'] ?? '';
  const unitUnconfirmed = Boolean(preview) && previewUnit === '' && distanceHeader !== '';
  const errorDetail = error ? summarizeErrorDetail(error.detail) : '';

  const mappedColumns = useMemo(() => new Set(Object.values(preview?.mapping ?? {})), [preview]);
  const unmappedHeaders = useMemo(
    () => headers.filter((header) => !mappedColumns.has(header)),
    [headers, mappedColumns],
  );
  const mappedCount = preview ? Object.keys(preview.mapping).length : 0;
  const issueCounts = useMemo(() => {
    const counts = { error: 0, warning: 0, info: 0 };
    for (const issue of preview?.issues ?? []) counts[issue.level] += 1;
    return counts;
  }, [preview]);

  const mappingValue = (key: CanonicalFieldKey): string =>
    key in overrides ? overrides[key] : (preview?.mapping[key] ?? '');

  const previewStale = Boolean(preview)
    && (
      CANONICAL_FIELDS.some((field) => mappingValue(field.key) !== (preview?.mapping[field.key] ?? ''))
      || distanceUnit !== previewUnit
      || tzOffset.trim() !== previewTzOffset.trim()
      || format !== previewFormat
    );

  const currentFields = (): Record<string, string> => {
    const fields: Record<string, string> = {};
    for (const field of CANONICAL_FIELDS) {
      const value = mappingValue(field.key);
      if (value) fields[field.key] = value;
      // 用户显式选了“（不映射）”时保留空串，交给后端按取消映射处理。
      else if (field.key in overrides) fields[field.key] = '';
    }
    return fields;
  };

  const buildMapping = (
    fieldsOverride: Record<string, string>,
    unitOverride: '' | DistanceUnit = distanceUnit,
    tzValue: string = tzOffset,
  ) => {
    const fields: Record<string, string> = {};
    for (const [key, value] of Object.entries(fieldsOverride)) fields[key] = value;
    const mapping: {
      fields: Record<string, string>;
      units?: { distance?: DistanceUnit };
      tz_offset_min?: number;
    } = { fields };
    if (unitOverride) mapping.units = { distance: unitOverride };
    const tz = Number.parseInt(tzValue, 10);
    if (!Number.isNaN(tz)) mapping.tz_offset_min = tz;
    return mapping;
  };

  const runPreview = async (
    fieldsOverride?: Record<string, string>,
    unitOverride: '' | DistanceUnit = distanceUnit,
    tzOverride: string = tzOffset,
  ) => {
    if (!file) return;
    const fields = fieldsOverride ?? currentFields();
    const requestFormat = format;
    const seq = ++previewSeqRef.current;
    setLoading(true);
    setError(null);
    try {
      const result = await previewImport({
        file,
        format: requestFormat === 'auto' ? undefined : requestFormat,
        mapping: buildMapping(fields, unitOverride, tzOverride),
      });
      if (seq !== previewSeqRef.current) return;
      setPreview(result);
      setPreviewUnit(unitOverride);
      setPreviewTzOffset(tzOverride);
      setPreviewFormat(requestFormat);
      setOverrides(fields);
      setResult(null);
      setExecuteError(null);
    } catch (cause) {
      if (seq !== previewSeqRef.current) return;
      setPreview(null);
      setError(ApiError.from(cause));
    } finally {
      if (seq === previewSeqRef.current) setLoading(false);
    }
  };

  const clearPreviewState = () => {
    setPreview(null);
    setPreviewUnit('');
    setPreviewTzOffset('');
    setPreviewFormat('auto');
    setError(null);
    setOverrides({});
    setTemplateNotice('');
    setResult(null);
    setExecuteError(null);
  };

  const handleFileChange = (selected: File | null) => {
    previewSeqRef.current += 1;
    executeSeqRef.current += 1;
    executingRef.current = false;
    setLoading(false);
    setExecuting(false);
    clearPreviewState();
    setDistanceUnit('');
    setTzOffset('');
    setFormat('auto');
    if (!selected) {
      setFile(null);
      return;
    }
    const extension = fileExtension(selected.name);
    if (extension !== 'csv' && extension !== 'json') {
      setFile(null);
      setError(new ApiError({
        code: 'UNSUPPORTED_FILE',
        message: t('importPanel.onlyCsvOrJson'),
      }));
      if (fileInputRef.current) fileInputRef.current.value = '';
      return;
    }
    if (selected.size > MAX_FILE_BYTES) {
      setFile(null);
      setError(new ApiError({
        code: 'FILE_TOO_LARGE',
        message: t('importPanel.fileLargerThan10'),
      }));
      if (fileInputRef.current) fileInputRef.current.value = '';
      return;
    }
    setFile(selected);
  };

  const resetAll = () => {
    previewSeqRef.current += 1;
    executeSeqRef.current += 1;
    executingRef.current = false;
    setLoading(false);
    setExecuting(false);
    setFile(null);
    setPreview(null);
    setPreviewUnit('');
    setPreviewTzOffset('');
    setPreviewFormat('auto');
    setFormat('auto');
    setError(null);
    setOverrides({});
    setDistanceUnit('');
    setTzOffset('');
    setTemplateNotice('');
    setResult(null);
    setExecuteError(null);
    if (fileInputRef.current) fileInputRef.current.value = '';
  };

  /** 预览里只要还有 error 级问题，就不允许写入（与后端规则校验一致）。 */
  const blockingIssues = preview ? preview.issues.filter((issue) => issue.level === 'error') : [];
  const canExecute = Boolean(file && preview)
    && blockingIssues.length === 0
    && !previewStale
    && !executing;

  const handleExecute = async () => {
    if (!file || !preview || blockingIssues.length > 0 || previewStale || executingRef.current) return;
    const seq = ++executeSeqRef.current;
    executingRef.current = true;
    setExecuting(true);
    setExecuteError(null);
    setResult(null);
    try {
      const executed = await executeImport({
        file,
        format: previewFormat === 'auto' ? undefined : previewFormat,
        mapping: buildMapping(preview.mapping, previewUnit, previewTzOffset),
      });
      if (seq !== executeSeqRef.current) return;
      setResult(executed);
      try {
        onImported?.(executed);
      } catch {
        // 导入已成功落库；派生视图刷新失败不影响本次结果展示。
      }
    } catch (cause) {
      if (seq !== executeSeqRef.current) return;
      setExecuteError(ApiError.from(cause));
    } finally {
      if (seq === executeSeqRef.current) {
        executingRef.current = false;
        setExecuting(false);
      }
    }
  };

  const handleApplyTemplate = async (template: ImportTemplate) => {
    if (!file) {
      setTemplateNotice(t('importPanel.chooseFileBeforeApplying'));
      return;
    }
    const fields: Record<string, string> = { ...template.mapping.fields };
    const unit = template.mapping.distanceUnit ?? '';
    setDistanceUnit(unit);
    setOverrides(fields);
    await runPreview(fields, unit);
    setTemplateNotice(t('importPanel.appliedTemplateReRan', { name: template.name }));
  };

  const handleSaveTemplate = () => {
    if (!preview || !templateName.trim()) {
      setTemplateNotice(t('importPanel.previewFirstThenEnter'));
      return;
    }
    const fields: Partial<Record<CanonicalFieldKey, string>> = {};
    for (const [key, value] of Object.entries(preview.mapping)) {
      fields[key as CanonicalFieldKey] = value;
    }
    const ok = saveTemplate(templateName, headers, {
      fields,
      distanceUnit: distanceUnit || undefined,
    });
    setTemplates(loadTemplates());
    setTemplateNotice(ok ? t('importPanel.savedTemplateStoredBrowser', { v1: templateName.trim() }) : t('importPanel.saveFailedBrowserStorage'));
    if (ok) setTemplateName('');
  };

  const handleDeleteTemplate = (name: string) => {
    deleteTemplate(name);
    setTemplates(loadTemplates());
    setTemplateNotice(t('importPanel.deletedTemplate', { name }));
  };

  return (
    <Card
      title={t('importPanel.importCsvJson')}
      description={t('importPanel.previewFirstThenRun')}
      actions={
        <span className="rounded-badge bg-neutral-soft px-2 py-1 text-caption text-ink-secondary">
          {t('importPanel.previewRunImport')}
        </span>
      }
    >
      <div className="space-y-5">
        {/* 1. 选文件与单位确认 */}
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-4">
          <div>
            <label className="mb-1 block text-caption text-ink-secondary" htmlFor="import-file">
              {t('importPanel.fileCsvJson10')}
            </label>
            <input
              id="import-file"
              ref={fileInputRef}
              type="file"
              accept=".csv,.json,text/csv,application/json"
              disabled={executing}
              className="w-full rounded-control border border-line bg-surface px-3 py-2 text-body"
              onChange={(event) => handleFileChange(event.target.files?.[0] ?? null)}
            />
            {file ? (
              <p className="mt-1 truncate text-caption text-ink-muted">
                {file.name} · {formatDecimal(file.size / 1024, 1)} KB
              </p>
            ) : null}
          </div>

          <div>
            <label className="mb-1 block text-caption text-ink-secondary" htmlFor="import-format">
              {t('importPanel.fileFormat')}
            </label>
            <select
              id="import-format"
              className="w-full rounded-control border border-line bg-surface px-3 py-2 text-body"
              value={format}
              disabled={executing}
              onChange={(event) => {
                setFormat(event.target.value as 'auto' | 'csv' | 'json');
                setResult(null);
                setExecuteError(null);
              }}
            >
              <option value="auto">{t('importPanel.autoDetect')}</option>
              <option value="csv">CSV</option>
              <option value="json">JSON</option>
            </select>
          </div>

          <div>
            <label className="mb-1 block text-caption text-ink-secondary" htmlFor="import-unit">
              {t('importPanel.distanceUnitMustBe')}
            </label>
            <select
              id="import-unit"
              className="w-full rounded-control border border-line bg-surface px-3 py-2 text-body"
              value={distanceUnit}
              disabled={executing}
              onChange={(event) => {
                setDistanceUnit(event.target.value as '' | DistanceUnit);
                setResult(null);
                setExecuteError(null);
              }}
            >
              {unitOptions().map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="mb-1 block text-caption text-ink-secondary" htmlFor="import-tz">
              {t('importPanel.timeZoneOffsetMinutes')}
            </label>
            <input
              id="import-tz"
              type="number"
              placeholder={t('importPanel.eG480Utc')}
              className="w-full rounded-control border border-line bg-surface px-3 py-2 text-body"
              value={tzOffset}
              disabled={executing}
              onChange={(event) => {
                setTzOffset(event.target.value);
                setResult(null);
                setExecuteError(null);
              }}
            />
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            className="rounded-control bg-accent px-4 py-2 text-body font-semibold text-on-accent disabled:cursor-not-allowed disabled:opacity-50"
            disabled={!file || loading || executing}
            onClick={() => void runPreview()}
          >
            {loading ? t('importPanel.parsing') : preview ? t('importPanel.reRunPreview') : t('importPanel.parsePreview')}
          </button>
          {preview ? (
            <button
              type="button"
              className="rounded-control border border-line bg-surface px-4 py-2 text-body text-ink"
              onClick={() => {
                setOverrides({});
                void runPreview({});
              }}
            >
              {t('importPanel.undoMappingChangesRestore')}
            </button>
          ) : null}
          <button
            type="button"
            className="rounded-control border border-line bg-surface px-4 py-2 text-body text-ink-secondary"
            onClick={resetAll}
          >
            {t('importPanel.clear')}
          </button>
          <span className="text-caption text-ink-muted">
            {t('importPanel.untilDistanceUnitConfirmed')}
          </span>
        </div>

        {/* 2. 错误 */}
        {error ? (
          <div className="rounded-card border border-danger/20 bg-danger-soft px-4 py-3">
            <p className="text-body font-semibold text-danger">
              {error.message} <span className="font-mono text-caption">[{error.code}]</span>
            </p>
            {errorDetail ? (
              <p className="mt-2 break-all text-caption text-ink-secondary">
                {errorDetail}
              </p>
            ) : null}
          </div>
        ) : null}

        {/* 3. 映射 */}
        {preview ? (
          <div className="rounded-card border border-line bg-surface-sunken p-4">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <p className="text-subtitle font-semibold text-ink">{t('importPanel.fieldMapping')}</p>
              <p className="text-caption text-ink-secondary">
                {t('importPanel.rowsEncoding', { total_rows: preview.total_rows, v2: preview.detected_format.toUpperCase(), encoding: preview.encoding })}
              </p>
            </div>
            <div className="grid grid-cols-1 gap-2 md:grid-cols-3">
              {CANONICAL_FIELDS.map((field) => (
                <label key={field.key} className="flex items-center gap-2 text-caption">
                  <span className="w-24 shrink-0 text-ink-secondary">
                    {field.label}
                    {field.required ? <span className="text-danger"> *</span> : null}
                  </span>
                  <select
                    className="min-w-0 flex-1 rounded-control border border-line bg-surface px-2 py-1.5 text-caption"
                    value={mappingValue(field.key)}
                    disabled={executing}
                    onChange={(event) => {
                      setOverrides((prev) => ({ ...prev, [field.key]: event.target.value }));
                      setResult(null);
                      setExecuteError(null);
                    }}
                  >
                    <option value="">{t('importPanel.notMapped')}</option>
                    {headers.map((header) => (
                      <option key={header} value={header}>
                        {header}
                      </option>
                    ))}
                  </select>
                </label>
              ))}
            </div>
            <div className="mt-4 grid grid-cols-2 gap-2 text-caption sm:grid-cols-4">
              <div className="rounded-control border border-line bg-surface px-3 py-2">
                <p className="text-ink-muted">{t('importPanel.recognizedFields')}</p>
                <p className="mt-1 tabular font-semibold text-ink">
                  {mappedCount}/{CANONICAL_FIELDS.length}
                </p>
              </div>
              <div className="rounded-control border border-line bg-surface px-3 py-2">
                <p className="text-ink-muted">{t('importPanel.unmappedColumns')}</p>
                <p className="mt-1 tabular font-semibold text-ink">{unmappedHeaders.length}</p>
              </div>
              <div className="rounded-control border border-line bg-surface px-3 py-2">
                <p className="text-ink-muted">{t('syncJobsPage.error')}</p>
                <p className="mt-1 tabular font-semibold text-danger">{issueCounts.error}</p>
              </div>
              <div className="rounded-control border border-line bg-surface px-3 py-2">
                <p className="text-ink-muted">{t('importPanel.levelWarning')}</p>
                <p className="mt-1 tabular font-semibold text-warning">{issueCounts.warning}</p>
              </div>
            </div>
            <p className="mt-2 break-words text-caption text-ink-secondary">
              {unmappedHeaders.length
                ? t('importPanel.unmappedFieldsKeptAs', { v1: unmappedHeaders.join(translate('listSeparator.enumeration')) })
                : t('importPanel.unmappedFieldsNoneEvery')}
            </p>
            <p className="mt-2 text-caption text-ink-muted">
              {t('importPanel.clickReRunPreview')}
            </p>
            {previewStale ? (
              <p className="mt-2 rounded-control border border-warning/20 bg-warning-soft px-3 py-2 text-caption text-warning">
                {t('importPanel.mappingUnitTimeZone')}
              </p>
            ) : null}
          </div>
        ) : null}

        {/* 4. 模板（本地） */}
        {preview ? (
          <div className="rounded-card border border-line bg-surface-sunken p-4">
            <div className="flex flex-wrap items-end gap-2">
              <div className="min-w-48 flex-1">
                <label className="mb-1 block text-caption text-ink-secondary" htmlFor="template-name">
                  {t('importPanel.mappingTemplateName')}
                </label>
                <input
                  id="template-name"
                  className="w-full rounded-control border border-line bg-surface px-3 py-2 text-body"
                  value={templateName}
                  onChange={(event) => setTemplateName(event.target.value)}
                  placeholder={t('importPanel.eGCorosFull')}
                />
              </div>
              <button
                type="button"
                className="rounded-control border border-line bg-surface px-4 py-2 text-body text-ink"
                onClick={handleSaveTemplate}
              >
                {t('importPanel.saveAsTemplate')}
              </button>
              <select
                className="rounded-control border border-line bg-surface px-3 py-2 text-body"
                defaultValue=""
                onChange={(event) => {
                  const name = event.target.value;
                  const selected = templates.find((item) => item.name === name);
                  if (selected) void handleApplyTemplate(selected);
                  event.target.value = '';
                }}
              >
                <option value="">{t('importPanel.applyExistingTemplate')}</option>
                {templates.map((item) => (
                  <option key={item.name} value={item.name}>
                    {item.name}
                    {item.signature === currentSignature ? t('importPanel.headersMatch') : ''}
                  </option>
                ))}
              </select>
              {templates.length ? (
                <button
                  type="button"
                  className="rounded-control border border-line bg-surface px-3 py-2 text-caption text-ink-secondary"
                  onClick={() => handleDeleteTemplate(templates[templates.length - 1].name)}
                >
                  {t('importPanel.deleteLatestTemplate')}
                </button>
              ) : null}
            </div>
            <p className="mt-2 text-caption text-ink-muted">
              {t('importPanel.templatesStoredBrowserNot', { templateNotice })}
            </p>
          </div>
        ) : null}

        {/* 5. 示例行 */}
        {preview ? (
          <div>
            <p className="mb-2 text-subtitle font-semibold text-ink">
              {t('importPanel.previewRawValuesFirst', { length: preview.sample_rows.length })}
            </p>
            {unitUnconfirmed ? (
              <p className="mb-2 rounded-card border border-warning/20 bg-warning-soft px-3 py-2 text-caption text-warning">
                {t('importPanel.distanceUnitNotConfirmed', { distanceHeader })}
              </p>
            ) : null}
            <div className="overflow-x-auto rounded-card border border-line">
              <table className="min-w-full text-caption">
                <thead className="bg-surface-sunken">
                  <tr>
                    <th className="px-3 py-2 text-left font-medium text-ink-secondary">{t('importPanel.row')}</th>
                    {headers.map((header) => (
                      <th key={header} className="whitespace-nowrap px-3 py-2 text-left font-medium text-ink-secondary">
                        {header}
                        {unitUnconfirmed && header === distanceHeader ? (
                          <span className="ml-2 rounded-badge bg-warning-soft px-1.5 py-0.5 text-[11px] font-normal text-warning">
                            {t('importPanel.unitNotConfirmedRaw')}
                          </span>
                        ) : null}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {preview.sample_rows.map((row, index) => (
                    <tr key={index} className="border-t border-line">
                      <td className="tabular px-3 py-1.5 text-ink-muted">{index + 1}</td>
                      {headers.map((header) => (
                        <td key={header} className="whitespace-nowrap px-3 py-1.5 text-ink">
                          {row[header] === null || row[header] === undefined ? '—' : String(row[header])}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        ) : null}

        {/* 6. 问题 */}
        {preview ? (
          <div>
            <p className="mb-2 text-subtitle font-semibold text-ink">{t('importPanel.issues', { length: preview.issues.length })}</p>
            {preview.issues.length === 0 ? (
              <p className="text-caption text-ink-secondary">{t('importPanel.noIssuesFound')}</p>
            ) : (
              <ul className="max-h-72 space-y-1 overflow-y-auto">
                {preview.issues.map((issue, index) => (
                  <li key={`${issue.row}-${issue.field}-${index}`} className="flex items-start gap-2 text-caption">
                    <span className="w-14 shrink-0 text-ink-muted">
                      {issue.row === 0 ? t('importPanel.fileLevel') : t('importPanel.row2', { row: issue.row })}
                    </span>
                    <span className={`shrink-0 rounded-badge px-1.5 py-0.5 ${LEVEL_STYLES[issue.level]}`}>
                      {levelLabels()[issue.level]}
                    </span>
                    <span className="shrink-0 font-mono text-[11px] text-ink-muted">{issue.field}</span>
                    <span className="min-w-0 text-ink-secondary">{issue.message}</span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        ) : null}

        {/* 7. 执行入库 */}
        {preview ? (
          <div className="rounded-card border border-line bg-surface-sunken p-4">
            <div className="flex flex-wrap items-center gap-3">
              <button
                type="button"
                className="rounded-control bg-accent px-4 py-2 text-body font-semibold text-on-accent disabled:cursor-not-allowed disabled:opacity-50"
                disabled={!canExecute || executing}
                title={
                  blockingIssues.length
                    ? t('importPanel.errorLevelIssuesExist')
                    : previewStale
                      ? t('importPanel.settingsChangedReRun')
                      : undefined
                }
                onClick={() => void handleExecute()}
              >
                {executing ? t('importPanel.writing') : t('importPanel.runImport')}
              </button>
              <p className="text-caption text-ink-secondary">
                {blockingIssues.length
                  ? t('importPanel.errorLevelIssuesRemain', { length: blockingIssues.length })
                  : previewStale
                    ? t('importPanel.mappingUnitTimeZone2')
                    : t('importPanel.writingDeduplicatesSourceExisting')}
              </p>
            </div>

            {executeError ? (
              <p className="mt-3 break-all rounded-control border border-danger/20 bg-danger-soft px-3 py-2 text-caption text-danger">
                {executeError.message}
              </p>
            ) : null}

            {result ? (
              <div className="mt-3 rounded-control border border-line bg-surface px-3 py-3">
                <p className="text-body font-semibold text-ink">{t('importPanel.importCompleteRows', { total: result.total })}</p>
                <p className="mt-1 text-caption text-ink-secondary">
                  {t('importPanel.createdUpdatedMergedSkipped', { created: result.created, merged: result.merged, skipped: result.skipped, failed: result.failed, v5: '  ' })}
                  <span className="text-ink-muted">
                    {t('importPanel.job', { sync_job_id: result.sync_job_id, status: result.status })}
                  </span>
                </p>
                {result.errors.length ? (
                  <ul className="mt-2 max-h-40 space-y-1 overflow-y-auto">
                    {result.errors.slice(0, 20).map((item, index) => (
                      <li key={`${item.row}-${index}`} className="text-caption text-danger">
                        {t('importPanel.row3', { row: item.row, message: item.message })}
                      </li>
                    ))}
                  </ul>
                ) : null}
                <p className="mt-2 text-caption text-ink-muted">
                  {t('importPanel.openActivitiesSeeResult')}
                </p>
                <Link
                  to="/activities"
                  className="mt-2 inline-flex items-center rounded-control border border-line bg-surface px-3 py-1.5 text-caption font-medium text-ink hover:bg-surface-muted"
                >
                  {t('importPanel.viewActivities')}
                </Link>
              </div>
            ) : null}
          </div>
        ) : null}
      </div>
    </Card>
  );
}


