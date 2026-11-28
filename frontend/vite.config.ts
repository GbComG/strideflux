import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';

// 前端不直连数据库、不接触凭证；所有业务数据经 /api/v1 由后端提供。
// 开发期通过 proxy 转发到本地 FastAPI（127.0.0.1:8000），避免 CORS 与硬编码域名。
export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: 5173,
    strictPort: true,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
    },
  },
  preview: {
    port: 4173,
    strictPort: true,
    // 一键启动用 preview 提供静态页面，API 仍转发到本地 FastAPI（与 run_backend 默认端口一致）。
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8001',
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    sourcemap: false,
    license: { fileName: 'assets/legal/frontend-licenses.md' },
  },
});
