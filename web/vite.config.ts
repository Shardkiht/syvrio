import { readFileSync } from 'node:fs';
import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';

const frontendPort = 7987;
const versionFile = new URL('../src/syvrio/__init__.py', import.meta.url);
const version = readFileSync(versionFile, 'utf8').match(/^__version__ = "([^"]+)"$/m)?.[1];
if (!version) throw new Error('Could not read the Syvrio package version.');

export default defineConfig({
  plugins: [react(), {
    name: 'syvrio-dev-favicon',
    apply: 'serve',
    transformIndexHtml(html, context) {
      return context.server
        ? html.replace('href="/syvrio.svg?v=2"', 'href="/src/app/dev-favicon.svg"')
        : html;
    },
  }],
  define: { 'import.meta.env.VITE_SYVRIO_VERSION': JSON.stringify(version) },
  // 将 Vite 和 Vitest 缓存放在项目内，兼容无法写入操作系统临时目录的环境。
  cacheDir: 'node_modules/.vite',
  server: {
    host: '127.0.0.1',
    port: frontendPort,
    strictPort: true,
    proxy: {
      '/api': { target: 'http://127.0.0.1:8746', changeOrigin: false },
    },
  },
  preview: { port: frontendPort, strictPort: true },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    // scripts/build_web.py 将 Vite 构建产物复制到 Python 包内。
    assetsDir: 'assets',
    rollupOptions: {
      output: {
        // 运行时依赖按族拆开：react 与 markdown 栈很少随版本变化，
        // 单独成块后应用代码更新不必让用户重新下载它们。
        manualChunks(id) {
          if (!id.includes('node_modules')) return undefined;
          if (/node_modules\/(react|react-dom|scheduler)\//.test(id)) return 'react';
          // 其余运行时依赖只有 markdown 栈（react-markdown / remark / rehype 及其传递依赖）。
          return 'markdown';
        },
      },
    },
  },
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./src/test/setup.ts'],
    css: false,
    pool: 'threads',
    poolOptions: { threads: { singleThread: true } },
  },
});
