/** activities 区域文案（由迁移工具初次生成，可直接手工维护；键名 = 文件分组.英文语义） */
import type { Messages } from '../../types';

const activitiesMore = {
  activityTypes: {
    running: 'Running',
    trailRunning: 'Trail running',
    treadmillRunning: 'Treadmill',
    cycling: 'Cycling',
    swimming: 'Swimming',
    walking: 'Walking',
    hiking: 'Hiking',
    strengthTraining: 'Strength training',
    other: 'Other',
  },
  streamChart: {
    heartRate: 'Heart rate',
    pace: 'Pace',
    elevation: 'Elevation',
    cadence: 'Cadence',
  },
  activityDetailPage: {
    detailTitle: 'Activity #{v1}',
    hrZonesNote: 'Only zone / lower_bpm / upper_bpm as returned by the backend; durations and shares that weren\'t provided are not shown.',
    trackCaption: '{length} samples / {original_points} original{v3} · green = start, red = end',
  },
  activityStreamCard: {
    pointsCount: '{original_points} pts',
    samplesCaption: '{length} samples / {v2} original{v3}',
  },
} satisfies Partial<Messages>;

export default activitiesMore;
