/** activities 区域文案（由迁移工具初次生成，可直接手工维护；键名 = 文件分组.英文语义） */

const activitiesMore = {
  activityTypes: {
    running: '跑步',
    trailRunning: '越野跑',
    treadmillRunning: '跑步机',
    cycling: '骑行',
    swimming: '游泳',
    walking: '步行',
    hiking: '徒步',
    strengthTraining: '力量训练',
    other: '其他',
  },
  streamChart: {
    heartRate: '心率',
    pace: '配速',
    elevation: '海拔',
    cadence: '步频',
  },
  activityDetailPage: {
    detailTitle: '活动详情 #{v1}',
    hrZonesNote: '仅展示后端返回的 zone / lower_bpm / upper_bpm；不展示未提供的时长或占比。 ',
    trackCaption: '采样点 {length} / 原始 {original_points}{v3} · 绿色为起点、红色为终点',
  },
  activityStreamCard: {
    pointsCount: '{original_points} 点',
    samplesCaption: '采样点 {length} / 原始 {v2}{v3}',
  },
};

export default activitiesMore;
