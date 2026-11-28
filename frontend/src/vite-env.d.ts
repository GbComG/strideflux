/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** 后端 API 基地址（含版本前缀），默认 /api/v1 */
  readonly VITE_API_BASE_URL?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}


