/** onboarding 区域文案（由迁移工具初次生成，可直接手工维护；键名 = 文件分组.英文语义） */

const onboarding = {
  modelSetupWizard: {
    enterValidServiceUrl: '请填写有效的服务地址、模型名称和密钥（远程服务须使用 HTTPS）。',
    saveFailedMakeSure: '保存失败：请确认 长风赴遥 已由桌面启动器打开（本机凭据初始化后才能加密保存密钥）。',
    firstTimeModelSetup: '首次模型配置',
    configureLlmServiceAgent: '配置 Agent 使用的大模型服务。此步骤可以跳过，本地运动数据管理与分析不受影响。',
    chooseModelProviderList: '选择模型服务商。列表只是地址模板，实际能否使用以随后的连接测试为准。',
    enterUrlManually: '手动填写地址',
    enterOpenaiCompatibleUrl: '手动填写 OpenAI 兼容地址',
    laterUseLocalFeatures: '以后再说（先使用本地功能）',
    customService: '自定义服务',
    chooseAgain: '重新选择',
    modelServiceUrlBase: '模型服务地址（Base URL）',
    keyEncryptedLocalCredentials: '密钥由本机凭据保护后加密保存，只会显示「已配置」状态，不会回显明文。',
    savingTesting: '保存并测试中…',
    saveTestConnection: '保存并测试连接',
    noKeyYetSkip: '暂时没有密钥，先跳过',
    setupCompleteConnectionOk: '配置成功 · 连接正常',
    savedButConnectionTest: '已保存，但连接测试未通过',
    modelHasNoPricing: '该模型没有配置价目与限额，出于预算保护无法发起实测调用。配置本身已保存，可稍后在设置页重试。',
    commonCausesInvalidKey: '常见原因：密钥无效、模型名称与供应商不匹配、网络或代理不可达、地址缺少 /v1 等兼容前缀。',
    getStarted: '开始使用',
    editConfiguration: '修改配置',
  },
  modelSetupPage: {
    configureModelServiceAgent: '配置 Agent 使用的模型服务。没有模型也可以先使用本地运动数据管理与分析。',
    wizard: '向导',
    whatStepSends: '这一步会发送什么',
    networkAccessHappensOnly: '仅在发起对话或主动测试连接时联网。',
    sentModelServiceYour: '发送给模型服务的内容：你的提问、必要的工具结果摘要、已确认的训练记忆。',
    notSentRawWorkout: '不发送：原始运动记录明细、完整数据库、本机凭据与 API Key 明文。',
    apiKeyStoredEncrypted: 'API Key 加密保存在本机数据库，只有当前 Windows 账户能解密。',
    everyModelCallSubject: '所有模型调用都受日/月预算与调用审计约束，超限会在请求前直接拒绝。',
  },
};

export default onboarding;
