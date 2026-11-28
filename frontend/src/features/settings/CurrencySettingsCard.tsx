import { useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import Card from '../../components/Card';
import { ApiError, request } from '../../api/client';
import { useApi } from '../../hooks/useApi';
import { useI18n } from '../../i18n';

const currencies = ['CNY', 'USD', 'JPY', 'EUR', 'KRW'] as const;
type Currency = typeof currencies[number];
type Preferences = {
  budget_currency: Currency;
  display_currency: Currency;
  daily_limit: string | null;
  monthly_limit: string | null;
};

interface Cost {
  id: number;
  model: string;
  original_amount: string | null;
  original_currency: Currency | null;
  budget_amount: string | null;
  budget_currency: Currency;
  display_amount: string | null;
  display_currency: Currency | null;
  estimated: boolean;
  status: string;
}

const settingsPath = '/settings/agent-currency';
const input = 'block w-full rounded-control border border-line-strong bg-surface-sunken px-3 py-2 text-body text-ink';

export function formatMoney(amount: string | null, currency: Currency | null): string {
  if (amount === null || currency === null) return '—';
  const digits = currency === 'JPY' || currency === 'KRW' ? 0 : 2;
  const [whole, fraction = ''] = amount.split('.');
  const padded = fraction.padEnd(digits + 1, '0');
  const scale = BigInt(10 ** digits);
  const rounded = BigInt(whole) * scale + BigInt(padded.slice(0, digits) || '0') +
    (padded[digits] >= '5' ? 1n : 0n);
  const integer = (rounded / scale).toLocaleString('zh-CN');
  const decimal = digits ? `.${(rounded % scale).toString().padStart(digits, '0')}` : '';
  return `${currency} ${integer}${decimal}`;
}

export default function CurrencySettingsCard({ onChange }: { onChange: () => void }) {
  const { t } = useI18n();
  const [form, setForm] = useState<Preferences | null>(null);
  const [error, setError] = useState('');
  const [saved, setSaved] = useState(false);
  const [saving, setSaving] = useState(false);
  const state = useApi(() => request<Preferences>(settingsPath), []);
  const usage = useApi(() => request<Cost[]>('/agent/usage-costs'), []);
  useEffect(() => {
    if (state.data) setForm(state.data);
  }, [state.data]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!form || saving) return;
    setError('');
    setSaved(false);
    setSaving(true);
    try {
      setForm(await request<Preferences>(settingsPath, { method: 'PUT', body: form }));
      setSaved(true);
      onChange();
    } catch (cause) {
      setError(ApiError.from(cause).message);
    } finally {
      setSaving(false);
    }
  }

  return <Card title={t('currencySettingsCard.budgetCost')} description={t('currencySettingsCard.budgetCurrencyUsedLimit')}>
    {state.error && <p role="alert">{state.error.message}</p>}
    {form && <form onSubmit={submit} className="space-y-3">
      <div className="grid gap-3 sm:grid-cols-2">
        <label>{t('currencySettingsCard.budgetCurrency')}
          <select className={input} value={form.budget_currency}
            onChange={(event) => setForm({ ...form, budget_currency: event.target.value as Currency })}>
            {currencies.map((currency) => <option key={currency}>{currency}</option>)}
          </select>
        </label>
        <label>{t('currencySettingsCard.displayCurrency')}
          <select className={input} value={form.display_currency}
            onChange={(event) => setForm({ ...form, display_currency: event.target.value as Currency })}>
            {currencies.map((currency) => <option key={currency}>{currency}</option>)}
          </select>
        </label>
        <label>{t('currencySettingsCard.dailyBudget')}
          <input className={input} required inputMode="decimal" value={form.daily_limit ?? ''}
            onChange={(event) => setForm({ ...form, daily_limit: event.target.value })} />
        </label>
        <label>{t('currencySettingsCard.monthlyBudget')}
          <input className={input} required inputMode="decimal" value={form.monthly_limit ?? ''}
            onChange={(event) => setForm({ ...form, monthly_limit: event.target.value })} />
        </label>
      </div>
      <button className="rounded-control border border-line px-3 py-2" type="submit" disabled={saving}>{t('currencySettingsCard.saveBudget')}</button>
      {saved && <p role="status">{t('currencySettingsCard.budgetSettingsSaved')}</p>}
      {error && <p role="alert">{error}</p>}
    </form>}
    <h3 className="mt-4 text-subtitle">{t('currencySettingsCard.recentModelUsage')}</h3>
    {usage.error && <p role="alert">{usage.error.message}</p>}
    {usage.loading && <p role="status">{t('currencySettingsCard.loadingCostLedger')}</p>}
    {usage.data?.length === 0 && <p className="text-ink-muted">{t('currencySettingsCard.noModelUsageShow')}</p>}
    {!!usage.data?.length && <div className="overflow-x-auto">
      <table className="w-full text-left text-body">
        <thead><tr><th scope="col">{t('currencySettingsCard.model')}</th><th scope="col">{t('currencySettingsCard.originalCost')}</th><th scope="col">{t('currencySettingsCard.budgetAccounting')}</th><th scope="col">{t('currencySettingsCard.displayedAmount')}</th></tr></thead>
        <tbody>{usage.data.map((row) => <tr key={row.id} className="border-t border-line">
          <th scope="row" className="py-2 pr-3 font-normal">{row.model}{row.estimated ? t('currencySettingsCard.estimated') : ''}</th>
          <td className="pr-3">{formatMoney(row.original_amount, row.original_currency)}</td>
          <td className="pr-3">{formatMoney(row.budget_amount, row.budget_currency)}</td>
          <td title={row.display_amount === null && row.display_currency ? t('currencySettingsCard.noUsableDisplayExchange') : undefined}>
            {formatMoney(row.display_amount, row.display_currency)}
          </td>
        </tr>)}</tbody>
      </table>
    </div>}
  </Card>;
}
