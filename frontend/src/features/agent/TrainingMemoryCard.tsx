import { useState } from 'react';
import { request } from '../../api/client';
import { useApi } from '../../hooks/useApi';
import Card from '../../components/Card';
import AnalysisErrorMessage from '../analysis/AnalysisErrorMessage';
import { ApiError } from '../../api/client';
import { useI18n, translate } from '../../i18n';

type FactValue = string | number[];
type Fact = { id: number; state: string; draft: { fact_key: string; value: FactValue } };
function factLabels(): Record<string, string> {
  return {
    training_background: translate('trainingMemoryCard.trainingBackground'), current_phase: translate('trainingMemoryCard.trainingPhase'), habit_fixed_days: translate('trainingMemoryCard.fixedTrainingDays'),
    constraint_terrain: translate('trainingMemoryCard.terrainConstraints'), constraint_equipment: translate('trainingMemoryCard.equipmentConstraints'),
  };
}

export default function TrainingMemoryCard() {
  const { t } = useI18n();
  const { data, loading, error, reload } = useApi(() =>
    request<{ items: Fact[] }>('/agent/memory?kind=fact&limit=50'), []);
  const [editing, setEditing] = useState<Fact | null>(null);
  const [text, setText] = useState('');
  const [pending, setPending] = useState(false);
  const [failure, setFailure] = useState<ApiError | null>(null);
  async function decide(fact: Fact, action: 'confirm' | 'reject' | 'delete' | 'edit') {
    setPending(true);
    setFailure(null);
    try {
      await request('/agent/memory/fact/' + fact.id + '/decision', {
        method: 'POST', body: action === 'edit'
          ? { action, draft: { fact_key: fact.draft.fact_key, value: text } } : { action },
      });
      setEditing(null);
      reload();
    } catch (cause) {
      setFailure(ApiError.from(cause));
    } finally {
      setPending(false);
    }
  }
  const facts = data?.items.filter(({ state }) => state === 'confirmed' || state === 'proposed') ?? [];
  return (
    <Card title={t('trainingMemoryCard.trainingMemory')} description={t('trainingMemoryCard.onlyContentYouConfirm')}>
      {loading ? <p role="status">{t('trainingMemoryCard.loadingTrainingMemory')}</p>
        : error ? <AnalysisErrorMessage error={error} onRetry={reload} />
        : !facts.length ? <p className="text-caption">{t('trainingMemoryCard.noTrainingMemoryYet')}</p>
        : <ul className="space-y-3 text-caption">
          {facts.map((fact) => <li key={fact.id} className="space-y-1">
            <p>{factLabels()[fact.draft.fact_key]} · {fact.state === 'confirmed' ? t('trainingMemoryCard.confirmed') : t('trainingMemoryCard.awaitingConfirmation')}</p>
            <p>{Array.isArray(fact.draft.value) ? fact.draft.value.join(t('listSeparator.enumeration')) : fact.draft.value}</p>
            {fact.state === 'proposed' ? <div className="flex gap-3">
              <button type="button" disabled={pending} onClick={() => void decide(fact, 'confirm')}>{t('common.confirm')}</button>
              <button type="button" disabled={pending} onClick={() => void decide(fact, 'reject')}>{t('trainingMemoryCard.reject')}</button>
            </div> : <div className="flex gap-3">
              {typeof fact.draft.value === 'string' && fact.draft.fact_key !== 'current_phase' &&
                <button type="button" disabled={pending} onClick={() => {
                  setEditing(fact);
                  setText(String(fact.draft.value));
                }}>{t('trainingMemoryCard.correct')}</button>}
              <button type="button" disabled={pending} onClick={() => {
                if (window.confirm(t('trainingMemoryCard.deleteTrainingMemory'))) void decide(fact, 'delete');
              }}>{t('common.delete')}</button>
            </div>}
          </li>)}
        </ul>}
      {editing && <form className="mt-3 space-y-2 text-caption" onSubmit={(event) => {
        event.preventDefault();
        void decide(editing, 'edit');
      }}>
        <label>{t('trainingMemoryCard.correctTrainingMemory')}
          <textarea className="block w-full rounded-control border border-line bg-surface" value={text} maxLength={512}
            onChange={(event) => setText(event.target.value)} />
        </label>
        <button type="submit" disabled={pending || !text.trim()}>{t('trainingMemoryCard.saveCorrection')}</button>{' '}
        <button type="button" onClick={() => setEditing(null)}>{t('common.cancel')}</button>
      </form>}
      {failure && <AnalysisErrorMessage error={failure} title={t('trainingMemoryCard.failedUpdateTrainingMemory')} />}
    </Card>
  );
}
