/** misc 区域文案（由迁移工具初次生成，可直接手工维护；键名 = 文件分组.英文语义） */
import type { Messages } from '../../types';

const misc = {
  notFoundPage: {
    pageNotFound: 'Page not found',
    addressDoesntMatchAny: 'This address doesn\'t match any page. Use the navigation to open a module, or go back to the overview.',
    backOverview: 'Back to overview',
  },
  apiClient: {
    requestFailed: 'Request failed',
    unknownBackendError: 'The backend returned an unknown error',
    requestFailedHttp: 'Request failed: HTTP {status} {statusText}',
    requestTimeout: 'Request timed out ({timeoutMs} ms): {url}',
    uploadTimeout: 'Upload timed out ({timeoutMs} ms): {url}',
    backendUnreachable: 'Cannot reach the backend: {url}',
  },
  apiCapabilities: {
    patchSourceUnimplemented: 'Editing a source’s configuration is not implemented yet (501)',
    deleteSourceUnimplemented: 'Deleting a source’s configuration is not implemented yet (501)',
    notRegistered: 'Capability not registered; requests are not allowed',
  },
  apiAgent: {
    realtimeUnavailable: 'Real-time status is temporarily unavailable',
  },
  apiData: {
    fieldStartedAt: 'Start time',
    fieldActivityType: 'Activity type',
    fieldDistance: 'Distance',
    fieldDuration: 'Duration',
    fieldAvgHr: 'Average HR',
    fieldMaxHr: 'Max HR',
    fieldAvgPace: 'Average pace',
    fieldTitle: 'Title',
    fieldNote: 'Note',
    exportFailedHttp: 'Export failed: HTTP {status}',
  },
} satisfies Partial<Messages>;

export default misc;
