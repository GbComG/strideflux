/** 训练计划月视图：按权威 JSON 渲染月历，点击某天看当日安排。
 *
 * 数据来源：`/training/plans/{id}` 返回的 `weeks[].sessions[]`（day=mon..sun），
 * 锚点优先用 `effective_from`（确认生效日），否则用计划里的 `start_date`；
 * 两者都没有时锚定到本周周一，并明确标注"未生效"。
 */
import { useMemo, useState } from 'react';
import { useI18n } from '../../i18n';
import type { PlanVersionContent, PlanSession } from '../../api/trainingAssets';

const DAY_KEYS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'] as const;

const KIND_TONE: Record<string, string> = {
  quality: 'bg-danger/15 text-danger',
  long: 'bg-accent/15 text-accent',
  easy: 'bg-success/15 text-success',
  strength: 'bg-line text-ink-secondary',
  rest: 'bg-surface-sunken text-ink-tertiary',
};

interface Props {
  plan: PlanVersionContent;
}

function mondayOf(date: Date): Date {
  const copy = new Date(date.getFullYear(), date.getMonth(), date.getDate());
  const shift = (copy.getDay() + 6) % 7;
  copy.setDate(copy.getDate() - shift);
  return copy;
}

/** 本地日期键（不能用 toISOString：东八区会被减到前一天）。 */
function localKey(date: Date): string {
  const month = String(date.getMonth() + 1).padStart(2, '0');
  const day = String(date.getDate()).padStart(2, '0');
  return `${date.getFullYear()}-${month}-${day}`;
}

function parseDate(value: string | null | undefined): Date | null {
  if (!value) return null;
  const parsed = new Date(value.length <= 10 ? `${value}T00:00:00` : value);
  return Number.isNaN(parsed.getTime()) ? null : parsed;
}

export default function PlanMonthView({ plan }: Props) {
  const { t } = useI18n();
  const anchor = parseDate(plan.effective_from) ?? parseDate((plan as { start_date?: string }).start_date);
  const start = useMemo(() => mondayOf(anchor ?? new Date()), [anchor]);

  const byDate = useMemo(() => {
    const map = new Map<string, PlanSession & { week: number }>();
    plan.weeks?.forEach((week, weekIndex) => {
      (week.sessions ?? []).forEach((session) => {
        const dayIndex = DAY_KEYS.indexOf(String(session.day).slice(0, 3) as typeof DAY_KEYS[number]);
        if (dayIndex < 0) return;
        const date = new Date(start);
        date.setDate(date.getDate() + weekIndex * 7 + dayIndex);
        map.set(localKey(date), { ...session, week: weekIndex + 1 });
      });
    });
    return map;
  }, [plan, start]);

  const [cursor, setCursor] = useState(() => new Date(start.getFullYear(), start.getMonth(), 1));
  const [selected, setSelected] = useState<string | null>(null);

  const cells = useMemo(() => {
    const first = new Date(cursor.getFullYear(), cursor.getMonth(), 1);
    const offset = (first.getDay() + 6) % 7;
    const daysInMonth = new Date(cursor.getFullYear(), cursor.getMonth() + 1, 0).getDate();
    const list: (string | null)[] = Array.from({ length: offset }, () => null);
    for (let day = 1; day <= daysInMonth; day += 1) {
      const date = new Date(cursor.getFullYear(), cursor.getMonth(), day);
      list.push(localKey(date));
    }
    while (list.length % 7 !== 0) list.push(null);
    return list;
  }, [cursor]);

  const shiftMonth = (delta: number) => {
    setCursor((current) => new Date(current.getFullYear(), current.getMonth() + delta, 1));
    setSelected(null);
  };

  const selectedSession = selected ? byDate.get(selected) : undefined;
  const monthLabel = `${cursor.getFullYear()}-${String(cursor.getMonth() + 1).padStart(2, '0')}`;

  return (
    <div>
      <div className="flex items-center justify-between">
        <button type="button" className="text-caption text-ink-secondary" aria-label={t('planMonth.prev')}
          onClick={() => shiftMonth(-1)}>‹</button>
        <span className="text-caption font-medium text-ink">{monthLabel}</span>
        <button type="button" className="text-caption text-ink-secondary" aria-label={t('planMonth.next')}
          onClick={() => shiftMonth(1)}>›</button>
      </div>
      {!anchor && <p className="mt-1 text-[11px] text-ink-tertiary">{t('planMonth.unanchored')}</p>}

      <div className="mt-1 grid grid-cols-7 gap-0.5 text-center text-[10px] text-ink-tertiary">
        {DAY_KEYS.map((day) => <span key={day}>{t(`planMonth.day_${day}`)}</span>)}
      </div>

      <div className="mt-0.5 grid grid-cols-7 gap-0.5">
        {cells.map((date, index) => {
          if (!date) return <span key={`empty-${index}`} />;
          const session = byDate.get(date);
          const day = Number(date.slice(8, 10));
          return (
            <button key={date} type="button" onClick={() => setSelected(date)}
              className={`flex h-9 flex-col items-center justify-center rounded text-[10px] ${
                selected === date ? 'ring-1 ring-accent' : ''} ${session ? KIND_TONE[session.kind] ?? 'bg-surface-sunken' : 'text-ink-tertiary'}`}>
              <span>{day}</span>
              {session && (
                <span className="truncate px-0.5">
                  {session.kind === 'rest' ? t('planMonth.rest') : `${session.distance_km ?? '—'}km`}
                </span>
              )}
            </button>
          );
        })}
      </div>

      {selectedSession && (
        <dl className="mt-2 space-y-0.5 rounded-card border border-line p-2 text-[11px]">
          <div className="flex justify-between"><dt>{t('planMonth.date')}</dt><dd>{selected}</dd></div>
          <div className="flex justify-between"><dt>{t('planMonth.kind')}</dt><dd>{selectedSession.kind}</dd></div>
          <div className="flex justify-between"><dt>{t('planMonth.week')}</dt><dd>{selectedSession.week}</dd></div>
          <div className="flex justify-between"><dt>{t('planMonth.distance')}</dt><dd>{selectedSession.distance_km ?? '—'} km</dd></div>
          <div className="flex justify-between"><dt>{t('planMonth.intensity')}</dt><dd>{selectedSession.intensity ?? '—'}</dd></div>
          <div className="flex justify-between"><dt>{t('planMonth.hrCap')}</dt><dd>{selectedSession.hr_cap ?? '—'}</dd></div>
        </dl>
      )}
    </div>
  );
}
