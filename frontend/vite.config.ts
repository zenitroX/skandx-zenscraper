import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    // Codespaces forwards ports through *.app.github.dev
    allowedHosts: ['.app.github.dev'],
    proxy: { '/api': { target: 'http://localhost:8000', ws: true } },
  },
});
