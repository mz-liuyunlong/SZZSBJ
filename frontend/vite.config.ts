import { walmartProductsLocalData } from './walmartProductsLocalData.ts'
import react from '@vitejs/plugin-react'
import { configDefaults, defineConfig } from 'vitest/config'
import { fileURLToPath, URL } from 'node:url'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), walmartProductsLocalData()],
  test: {
    exclude: [...configDefaults.exclude, 'e2e/**'],
    testTimeout: 15_000,
    fileParallelism: false,
    maxWorkers: 1,
    hookTimeout: 15_000,
  },
  server: {
    proxy: {
      '/api': 'http://127.0.0.1:8010',
    },
  },
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
})
