/** misc 区域文案（由迁移工具初次生成，可直接手工维护；键名 = 文件分组.英文语义） */

const misc = {
  notFoundPage: {
    pageNotFound: '页面不存在',
    addressDoesntMatchAny: '该路径未匹配任何页面。请从导航进入某个模块，或返回概览。',
    backOverview: '返回概览',
  },
  apiClient: {
    requestFailed: '请求失败',
    unknownBackendError: '后端返回未知错误',
    requestFailedHttp: '请求失败：HTTP {status} {statusText}',
    requestTimeout: '请求超时（{timeoutMs}ms）：{url}',
    uploadTimeout: '上传超时（{timeoutMs}ms）：{url}',
    backendUnreachable: '无法连接后端：{url}',
  },
  apiCapabilities: {
    patchSourceUnimplemented: '修改数据源配置尚未实现（501）',
    deleteSourceUnimplemented: '删除数据源配置尚未实现（501）',
    notRegistered: '能力未登记，禁止发起请求',
  },
  apiAgent: {
    realtimeUnavailable: '实时状态暂不可用',
  },
  apiData: {
    fieldStartedAt: '开始时间',
    fieldActivityType: '运动类型',
    fieldDistance: '距离',
    fieldDuration: '时长',
    fieldAvgHr: '平均心率',
    fieldMaxHr: '最大心率',
    fieldAvgPace: '平均配速',
    fieldTitle: '标题',
    fieldNote: '备注',
    exportFailedHttp: '导出失败：HTTP {status}',
  },
};

export default misc;
