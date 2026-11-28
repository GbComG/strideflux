import { request } from './client';

export type LinkAction = 'confirm' | 'reject' | 'unlink' | 'restore' | 'switch_primary';

export interface LinkRecord {
  activity_id: number;
  source_id: number;
  source_type: string;
  started_at: string;
  activity_type: string;
  distance_m: number;
  duration_s: number;
}

export interface LinkEvidence {
  start_delta_s: number;
  distance_ratio: number;
  duration_ratio: number;
  fingerprint: 'strong' | 'partial';
  gps_start_delta_m: number | null;
}

export interface LinkPair {
  target: LinkRecord;
  duplicate: LinkRecord;
  confidence: number;
  evidence: LinkEvidence;
}

export interface LinkCandidate extends LinkPair { ambiguous: boolean }

export interface LinkHistory extends LinkPair {
  revision: number;
  state: 'linked' | 'rejected' | 'unlinked';
  action: LinkAction;
  primary_source_id: number;
  created_at: string;
}

interface Page<T> { items: T[]; next_offset: number | null }

export function getLinkCandidates(offset: number) {
  return request<Page<LinkCandidate>>(`/activities/link-candidates?offset=${offset}`);
}

export function getLinkHistory(offset: number, allEvents = false) {
  return request<Page<LinkHistory>>(`/activities/link-history?offset=${offset}&all_events=${allEvents}`);
}

export function decideActivityLink(pair: LinkPair, action: LinkAction, revision: number, primarySourceId?: number) {
  return request<LinkHistory>(`/activities/${pair.target.activity_id}/link-decisions`, {
    method: 'POST',
    body: {
      action, duplicate_id: pair.duplicate.activity_id, expected_revision: revision,
      ...(primarySourceId === undefined ? {} : { primary_source_id: primarySourceId }),
    },
  });
}
