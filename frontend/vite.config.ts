import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'

/** Forward same-origin API calls to one trusted backend without embedding credentials. */
export default defineConfig(({ mode }) => {
  const { VISION_API_TARGET = 'http://127.0.0.1:8000' } = loadEnv(mode, '.', 'VISION_')
  const proxy = {
    target: VISION_API_TARGET,
    changeOrigin: true,
    timeout: 660_000,
    proxyTimeout: 660_000,
  }
  return {
    plugins: [react()],
    server: { port: 5173, strictPort: true, proxy: { '/api': proxy, '/health': proxy } },
  }
})
