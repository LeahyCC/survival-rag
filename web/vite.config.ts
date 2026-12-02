import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// In dev, Vite serves the pages on :5173 and passes API and PDF requests to `rag serve` on :8000,
// and the picker's API to `rag picker` on :8001.
// In production, each server serves the built files itself, so there is no proxy.
const API = 'http://127.0.0.1:8000'
const PICKER_API = 'http://127.0.0.1:8001'

export default defineConfig({
  plugins: [react()],
  server: { proxy: { '/api': API, '/pdf': API, '/picker/api': PICKER_API } },
  // Two pages from one build: the question app (index.html) and the Corpus Picker (picker.html).
  // Paths are from the web/ folder, where `npm run build` runs.
  build: { rollupOptions: { input: { main: 'index.html', picker: 'picker.html' } } },
})
