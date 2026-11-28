/**
 * 业务域：训练记录（activities）
 * Phase 1 只建立聚合入口：页面通过本目录引入域内能力，后续列表/详情/筛选组件在此生长。
 * 不在此处做任何统计或派生字段计算。
 */
export { listActivities, getActivity, deleteActivity } from '../../api/activities';
export type { Activity, ActivityDetail, ActivityPage, ListActivitiesParams } from '../../api/types';
export const ACTIVITIES_DOMAIN = 'activities' as const;
export const ACTIVITIES_IMPLEMENTED_IN = 'Phase 2' as const;


