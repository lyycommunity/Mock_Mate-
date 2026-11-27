import { defineConfig } from 'vitest/config'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  plugins: [vue()],
  server: {
    port: 5173,
    host: true,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:18633',
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    // 方案 C5：按依赖分包，避免单个 vendor chunk 过大、提升缓存命中
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes('node_modules')) return
          if (id.includes('chart.js')) return 'vendor-chart'
          if (id.includes('marked')) return 'vendor-markdown'
          if (id.includes('/vue/') || id.includes('vue-router') || id.includes('pinia') || id.includes('@vue/')) {
            return 'vendor-vue'
          }
          return 'vendor'
        },
      },
    },
  },
  test: {
    environment: 'jsdom',
  },
})
