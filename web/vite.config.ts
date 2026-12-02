import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// In dev, Vite serves the pages on :5173 and passes API and PDF requests to `rag serve` on :8000.
// In production, each server serves the built files itself, so there is no proxy.
// There is no proxy for the picker on purpose. Its API accepts only its own host and origin
// (127.0.0.1:8001 or localhost:8001), and through Vite the browser would send localhost:5173. Do not
// loosen those checks for dev: run the picker from the build (`npm run build`, then `rag picker`).
const API = 'http://127.0.0.1:8000'

export default defineConfig({
  plugins: [react()],
  server: { proxy: { '/api': API, '/pdf': API } },
  // Two pages from one build: the question app (index.html) and the Corpus Picker (picker.html).
  // Paths are from the web/ folder, where `npm run build` runs.
  build: { rollupOptions: { input: { main: 'index.html', picker: 'picker.html' } } },
})
