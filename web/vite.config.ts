import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// In dev, Vite serves the page on :5173 and passes API and PDF requests to `rag serve` on :8000.
// In production, `rag serve` serves the built files itself, so there is no proxy.
const API = 'http://127.0.0.1:8000'

export default defineConfig({
  plugins: [react()],
  server: { proxy: { '/api': API, '/pdf': API } },
})
