/** onboarding 区域文案（由迁移工具初次生成，可直接手工维护；键名 = 文件分组.英文语义） */
import type { Messages } from '../../types';

const onboarding = {
  modelSetupWizard: {
    enterValidServiceUrl: 'Enter a valid service URL, model name and API key (remote services must use HTTPS).',
    saveFailedMakeSure: 'Save failed: make sure StrideFlux was opened by the desktop launcher (the key can only be encrypted once local credentials are initialized).',
    firstTimeModelSetup: 'First-time model setup',
    configureLlmServiceAgent: 'Configure the LLM service the Agent uses. You can skip this step; local workout data management and analysis are unaffected.',
    chooseModelProviderList: 'Choose a model provider. The list only provides URL templates; whether one actually works is decided by the connection test that follows.',
    enterUrlManually: 'Enter URL manually',
    enterOpenaiCompatibleUrl: 'Enter an OpenAI-compatible URL manually',
    laterUseLocalFeatures: 'Later (use local features for now)',
    customService: 'Custom service',
    chooseAgain: 'Choose again',
    modelServiceUrlBase: 'Model service URL (Base URL)',
    keyEncryptedLocalCredentials: 'The key is encrypted with local credentials before being stored. Only a “Configured” status is shown; the plaintext is never echoed back.',
    savingTesting: 'Saving and testing…',
    saveTestConnection: 'Save and test connection',
    noKeyYetSkip: 'No key yet, skip for now',
    setupCompleteConnectionOk: 'Setup complete · Connection OK',
    savedButConnectionTest: 'Saved, but the connection test failed',
    modelHasNoPricing: 'This model has no pricing or limits configured, so a live test call cannot be made (budget protection). The configuration itself is saved; you can retry later in Settings.',
    commonCausesInvalidKey: 'Common causes: invalid key, model name not matching the provider, network or proxy unreachable, or a URL missing a compatibility prefix such as /v1.',
    getStarted: 'Get started',
    editConfiguration: 'Edit configuration',
  },
  modelSetupPage: {
    configureModelServiceAgent: 'Configure the model service the Agent uses. Without a model you can still use local workout data management and analysis.',
    wizard: 'Wizard',
    whatStepSends: 'What this step sends',
    networkAccessHappensOnly: 'Network access happens only when you start a chat or test the connection on purpose.',
    sentModelServiceYour: 'Sent to the model service: your question, necessary tool-result summaries, and confirmed training memories.',
    notSentRawWorkout: 'Not sent: raw workout record details, the full database, local credentials, and the plaintext API key.',
    apiKeyStoredEncrypted: 'The API key is stored encrypted in the local database and can only be decrypted by the current Windows account.',
    everyModelCallSubject: 'Every model call is subject to daily/monthly budgets and call auditing; requests over the limit are rejected before they are sent.',
  },
} satisfies Partial<Messages>;

export default onboarding;
