import { type FormEvent, useEffect, useState } from 'react';
import Card from '../../components/Card';
import Skeleton from '../../components/Skeleton';
import { useApi } from '../../hooks/useApi';
import { useToast } from '../../components/Toast';
import { getProfile, updateProfile } from '../../api/profile';
import { ApiError } from '../../api/client';
import { publishUserTimeZone } from '../../hooks/useUserTimeZone';
import { isValidIanaTimeZone, summarizeErrorDetail } from '../../lib/format';
import type { HrZoneModel, Profile, ProfileUpdate } from '../../api/types';
import { useI18n, translate } from '../../i18n';

/**
 * 身体指标与心率基线设置（D-18）。
 * 数据来自 GET/PUT /profile/me；区间边界与心率区间分布始终由后端计算，
 * 本卡片只做读取、编辑与回传，不在前端推导任何 bpm 区间。
 *
 * 口径边界：后端 `exclude_none=True`，空数值字段省略回传，不清空已存基线；
 * 自定义区间（manual 模型的 hr_zones）本期不在界面编辑，保持后端现值。
 */

/**
 * 区间模型选项：产品默认按心率储备（HRR / Karvonen）计算。
 * 旧的 `percent_max`（最大心率百分比）不再是可选基准：后端读取该历史值时也按 HRR 解释，
 * 因此这里不再提供该选项，避免“界面上能选、实际不生效”的口径分裂。
 */
function hrZoneModelOptions(): { value: HrZoneModel; label: string }[] {
  return [
    { value: 'karvonen', label: translate('profileBaselineCard.heartRateReserveKarvonen') },
    { value: 'lthr', label: translate('profileBaselineCard.lactateThresholdHeartRate') },
    { value: 'manual', label: translate('profileBaselineCard.customZoneBoundaries') },
  ];
}

function weekStartOptions(): string[] {
  return [translate('common.weekdays.sun'), translate('common.weekdays.mon'), translate('common.weekdays.tue'), translate('common.weekdays.wed'), translate('common.weekdays.thu'), translate('common.weekdays.fri'), translate('common.weekdays.sat')];
}

interface Draft {
  displayName: string;
  weightKg: string;
  heightCm: string;
  birthYear: string;
  hrMax: string;
  hrRest: string;
  hrLthr: string;
  timezone: string;
  model: HrZoneModel;
  units: 'metric' | 'imperial';
  weekStart: string;
  excludeSimulated: boolean;
}

function draftFromProfile(profile: Profile): Draft {
  return {
    displayName: profile.display_name ?? '',
    weightKg: profile.weight_kg === null ? '' : String(profile.weight_kg),
    heightCm: profile.height_cm === null ? '' : String(profile.height_cm),
    birthYear: profile.birth_year === null ? '' : String(profile.birth_year),
    hrMax: profile.hr_max === null ? '' : String(profile.hr_max),
    hrRest: profile.hr_rest === null ? '' : String(profile.hr_rest),
    hrLthr: profile.hr_lthr === null ? '' : String(profile.hr_lthr),
    timezone: profile.timezone,
    // 历史值 percent_max 按 HRR 解释（后端同样映射），界面显示实际生效的基准。
    model: profile.hr_zone_model === 'percent_max' ? 'karvonen' : profile.hr_zone_model,
    units: profile.preferred_units,
    weekStart: String(profile.week_start),
    excludeSimulated: profile.exclude_simulated,
  };
}

/** 解析非空数值；空串返回 undefined，非法输入返回 NaN */
function parseNumber(value: string): number | undefined {
  const trimmed = value.trim();
  if (!trimmed) return undefined;
  const parsed = Number(trimmed);
  return Number.isFinite(parsed) ? parsed : NaN;
}

interface BuiltPayload {
  payload: ProfileUpdate;
  errors: Record<string, string>;
}

/** 与后端 schemas/user.py 的取值范围对齐做前端预检；后端 422 仍是最终裁决。 */
function buildPayload(draft: Draft): BuiltPayload {
  const errors: Record<string, string> = {};
  const payload: ProfileUpdate = {
    display_name: draft.displayName.trim() || null,
    timezone: draft.timezone.trim(),
    hr_zone_model: draft.model,
    preferred_units: draft.units,
    week_start: Number(draft.weekStart),
    exclude_simulated: draft.excludeSimulated,
  };

  const weight = parseNumber(draft.weightKg);
  if (weight !== undefined && (Number.isNaN(weight) || weight < 0 || weight > 500)) {
    errors.weightKg = translate('profileBaselineCard.weightMustBeBetween');
  } else if (weight !== undefined) {
    payload.weight_kg = weight;
  }

  const height = parseNumber(draft.heightCm);
  if (height !== undefined && (Number.isNaN(height) || height < 50 || height > 260)) {
    errors.heightCm = translate('profileBaselineCard.heightMustBeBetween');
  } else if (height !== undefined) {
    payload.height_cm = Math.round(height);
  }

  const birthYear = parseNumber(draft.birthYear);
  if (birthYear !== undefined && (Number.isNaN(birthYear) || birthYear < 1900 || birthYear > 2100)) {
    errors.birthYear = translate('profileBaselineCard.birthYearMustBe');
  } else if (birthYear !== undefined) {
    payload.birth_year = Math.round(birthYear);
  }

  const hrMax = parseNumber(draft.hrMax);
  if (hrMax !== undefined && (Number.isNaN(hrMax) || hrMax < 60 || hrMax > 260)) {
    errors.hrMax = translate('profileBaselineCard.maximumHeartRateMust');
  } else if (hrMax !== undefined) {
    payload.hr_max = Math.round(hrMax);
  }

  const hrRest = parseNumber(draft.hrRest);
  if (hrRest !== undefined && (Number.isNaN(hrRest) || hrRest < 25 || hrRest > 150)) {
    errors.hrRest = translate('profileBaselineCard.restingHeartRateMust');
  } else if (hrRest !== undefined) {
    payload.hr_rest = Math.round(hrRest);
  }

  const hrLthr = parseNumber(draft.hrLthr);
  if (hrLthr !== undefined && (Number.isNaN(hrLthr) || hrLthr < 60 || hrLthr > 260)) {
    errors.hrLthr = translate('profileBaselineCard.lactateThresholdHeartRate2');
  } else if (hrLthr !== undefined) {
    payload.hr_lthr = Math.round(hrLthr);
  }

  if (!payload.timezone) {
    errors.timezone = translate('profileBaselineCard.timeZoneCannotBe');
  } else if (!isValidIanaTimeZone(payload.timezone)) {
    errors.timezone = translate('profileBaselineCard.notValidIanaTime');
  }

  return { payload, errors };
}

/** 当前模型还缺哪些基线字段（仅作界面指引，不替代后端 409 判定） */
function missingBaselineFields(draft: Draft): string[] {
  const missing: string[] = [];
  if (draft.model === 'karvonen') {
    // HRR = HRmax − HRrest：两个参数都必需，缺失时不回退到最大心率百分比。
    if (!draft.hrMax.trim()) missing.push(translate('profileBaselineCard.maximumHeartRateHr'));
    if (!draft.hrRest.trim()) missing.push(translate('profileBaselineCard.restingHeartRateHr'));
  } else if (draft.model === 'lthr') {
    if (!draft.hrLthr.trim()) missing.push(translate('profileBaselineCard.lactateThresholdHeartRate3'));
  } else {
    missing.push(translate('profileBaselineCard.customZoneBoundariesBackend'));
  }
  return missing;
}

const INPUT_CLASS =
  'mt-1 w-full rounded-control border border-line bg-surface px-3 py-1.5 text-caption text-ink';
const LABEL_CLASS = 'block text-caption text-ink-secondary';

export default function ProfileBaselineCard() {
  const { t } = useI18n();
  const { push } = useToast();
  const { data, error, loading, reload } = useApi<Profile>(() => getProfile(), []);

  const [draft, setDraft] = useState<Draft | null>(null);
  const [saving, setSaving] = useState(false);
  const [actionError, setActionError] = useState('');
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});

  // 后端档案回来后同步到草稿；编辑过程中不被后续请求覆盖。
  useEffect(() => {
    if (data) setDraft(draftFromProfile(data));
  }, [data]);

  const setField = <K extends keyof Draft>(key: K, value: Draft[K]) => {
    setDraft((current) => (current ? { ...current, [key]: value } : current));
  };

  const handleSave = async (event: FormEvent) => {
    event.preventDefault();
    if (!draft) return;
    setSaving(true);
    setActionError('');
    setFieldErrors({});

    const built = buildPayload(draft);
    if (Object.keys(built.errors).length > 0) {
      setFieldErrors(built.errors);
      setSaving(false);
      return;
    }

    try {
      await updateProfile(built.payload);
      // 新时区即时写入共享缓存，其它页面无需刷新即可按新时区展示。
      publishUserTimeZone(built.payload.timezone);
      reload();
      push('profileBaselineCard.bodyMetricsBaselinesSaved', 'success');
    } catch (cause) {
      const apiError = ApiError.from(cause);
      const detail = summarizeErrorDetail(apiError.detail);
      setActionError(`${apiError.code} · ${apiError.message}${detail ? ` · ${detail}` : ''}`);
    } finally {
      setSaving(false);
    }
  };

  const missing = draft ? missingBaselineFields(draft) : [];

  return (
    <Card
      title={t('profileBaselineCard.bodyMetricsHeartRate')}
      description={t('profileBaselineCard.afterSavingHeartRate')}
    >
      {loading ? (
        <Skeleton lines={6} />
      ) : error ? (
        <div className="rounded-panel border border-danger/30 bg-danger-soft p-4">
          <p className="text-body font-medium text-danger">{t('profileBaselineCard.failedLoadProfile')}</p>
          <p className="mt-1 text-caption text-ink-secondary">
            {error.code} · {error.message}
          </p>
          <button
            type="button"
            onClick={reload}
            className="mt-3 rounded-control border border-line-strong bg-surface px-3 py-1.5 text-caption text-ink"
          >
            {t('common.retry')}
          </button>
        </div>
      ) : !draft ? (
        <p className="text-caption text-ink-muted">{t('profileBaselineCard.backendReturnedNoBody')}</p>
      ) : (
        <form onSubmit={handleSave} className="space-y-4">
          {actionError ? (
            <p className="rounded-control border border-danger/20 bg-danger-soft px-3 py-2 text-caption text-danger">
              {actionError}
            </p>
          ) : null}

          {missing.length > 0 ? (
            <div className="rounded-panel border border-warning/30 bg-warning-soft px-3 py-3 text-[12px] leading-relaxed text-warning">
              {t('profileBaselineCard.currentModelStillMissing', { v1: missing.join(t('listSeparator.enumeration')) })}
            </div>
          ) : null}

          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-3">
            <div>
              <label className={LABEL_CLASS} htmlFor="profile-display-name">
                {t('profileBaselineCard.displayName')}
              </label>
              <input
                id="profile-display-name"
                className={INPUT_CLASS}
                maxLength={128}
                value={draft.displayName}
                onChange={(event) => setField('displayName', event.target.value)}
              />
            </div>
            <div>
              <label className={LABEL_CLASS} htmlFor="profile-weight">
                {t('profileBaselineCard.weightKg')}
              </label>
              <input
                id="profile-weight"
                inputMode="decimal"
                className={INPUT_CLASS}
                value={draft.weightKg}
                onChange={(event) => setField('weightKg', event.target.value)}
              />
              {fieldErrors.weightKg ? <p className="mt-1 text-[11px] text-danger">{fieldErrors.weightKg}</p> : null}
            </div>
            <div>
              <label className={LABEL_CLASS} htmlFor="profile-height">
                {t('profileBaselineCard.heightCm')}
              </label>
              <input
                id="profile-height"
                inputMode="numeric"
                className={INPUT_CLASS}
                value={draft.heightCm}
                onChange={(event) => setField('heightCm', event.target.value)}
              />
              {fieldErrors.heightCm ? <p className="mt-1 text-[11px] text-danger">{fieldErrors.heightCm}</p> : null}
            </div>
            <div>
              <label className={LABEL_CLASS} htmlFor="profile-birth-year">
                {t('profileBaselineCard.birthYear')}
              </label>
              <input
                id="profile-birth-year"
                inputMode="numeric"
                className={INPUT_CLASS}
                value={draft.birthYear}
                onChange={(event) => setField('birthYear', event.target.value)}
              />
              {fieldErrors.birthYear ? <p className="mt-1 text-[11px] text-danger">{fieldErrors.birthYear}</p> : null}
            </div>
            <div>
              <label className={LABEL_CLASS} htmlFor="profile-hr-max">
                {t('profileBaselineCard.maximumHeartRateHr2')}
              </label>
              <input
                id="profile-hr-max"
                inputMode="numeric"
                className={INPUT_CLASS}
                value={draft.hrMax}
                onChange={(event) => setField('hrMax', event.target.value)}
              />
              {fieldErrors.hrMax ? <p className="mt-1 text-[11px] text-danger">{fieldErrors.hrMax}</p> : null}
            </div>
            <div>
              <label className={LABEL_CLASS} htmlFor="profile-hr-rest">
                {t('profileBaselineCard.restingHeartRateHr2')}
              </label>
              <input
                id="profile-hr-rest"
                inputMode="numeric"
                className={INPUT_CLASS}
                value={draft.hrRest}
                onChange={(event) => setField('hrRest', event.target.value)}
              />
              {fieldErrors.hrRest ? <p className="mt-1 text-[11px] text-danger">{fieldErrors.hrRest}</p> : null}
            </div>
            <div>
              <label className={LABEL_CLASS} htmlFor="profile-hr-lthr">
                {t('profileBaselineCard.lactateThresholdHeartRate4')}
              </label>
              <input
                id="profile-hr-lthr"
                inputMode="numeric"
                className={INPUT_CLASS}
                value={draft.hrLthr}
                onChange={(event) => setField('hrLthr', event.target.value)}
              />
              {fieldErrors.hrLthr ? <p className="mt-1 text-[11px] text-danger">{fieldErrors.hrLthr}</p> : null}
            </div>
            <div>
              <label className={LABEL_CLASS} htmlFor="profile-timezone">
                {t('profileBaselineCard.timeZoneIana')}
              </label>
              <input
                id="profile-timezone"
                className={INPUT_CLASS}
                maxLength={64}
                value={draft.timezone}
                onChange={(event) => setField('timezone', event.target.value)}
              />
              {fieldErrors.timezone ? <p className="mt-1 text-[11px] text-danger">{fieldErrors.timezone}</p> : null}
            </div>
            <div>
              <label className={LABEL_CLASS} htmlFor="profile-zone-model">
                {t('profileBaselineCard.heartRateZoneModel')}
              </label>
              <select
                id="profile-zone-model"
                className={INPUT_CLASS}
                value={draft.model}
                onChange={(event) => setField('model', event.target.value as HrZoneModel)}
              >
                {hrZoneModelOptions().map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </select>
              <p className="mt-1 text-[11px] leading-relaxed text-ink-muted">
                {t('profileBaselineCard.hrrExplanation')}
              </p>
            </div>
            <div>
              <label className={LABEL_CLASS} htmlFor="profile-units">
                {t('analysisDefinitionCard.displayUnit')}
              </label>
              <select
                id="profile-units"
                className={INPUT_CLASS}
                value={draft.units}
                onChange={(event) => setField('units', event.target.value as 'metric' | 'imperial')}
              >
                <option value="metric">{t('profileBaselineCard.metricKmKg')}</option>
                <option value="imperial">{t('profileBaselineCard.imperial')}</option>
              </select>
            </div>
            <div>
              <label className={LABEL_CLASS} htmlFor="profile-week-start">
                {t('profileBaselineCard.weekStarts')}
              </label>
              <select
                id="profile-week-start"
                className={INPUT_CLASS}
                value={draft.weekStart}
                onChange={(event) => setField('weekStart', event.target.value)}
              >
                {weekStartOptions().map((label, index) => (
                  <option key={label} value={index}>
                    {label}
                  </option>
                ))}
              </select>
            </div>
            <div className="flex items-end pb-1.5">
              <label className="flex items-center gap-2 text-caption text-ink-secondary">
                <input
                  type="checkbox"
                  checked={draft.excludeSimulated}
                  onChange={(event) => setField('excludeSimulated', event.target.checked)}
                />
                {t('profileBaselineCard.excludeSimulatedDataStatistics')}
              </label>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-3 border-t border-line pt-3">
            <button
              type="submit"
              disabled={saving}
              className="rounded-control bg-accent px-4 py-1.5 text-caption font-medium text-on-accent disabled:opacity-50"
            >
              {saving ? t('common.saving') : t('profileBaselineCard.saveBaselines')}
            </button>
            <span className="text-[11px] text-ink-muted">
              {t('profileBaselineCard.onlyBodyMetricsPreferences')}
            </span>
          </div>
        </form>
      )}
    </Card>
  );
}
