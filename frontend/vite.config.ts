// FILE: frontend/vite.config.ts
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import path from 'node:path';

export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: { '@': path.resolve(__dirname, './src') },
  },
  server: {
    port: 5173,
    // allowedHosts belirtilmez: Vite varsayılanı yalnızca localhost ve IP adreslerine izin verir (DNS-rebinding koruması).
    proxy: {
      // SSE akışlarının tamponlanmadan geçmesi için proxy doğrudan backend'e yönlenir.
      // xfwd: gerçek istemci adresi X-Forwarded-For'a eklenir (LAN modunda belirteç denetimi için gerekli).
      '/api': { target: 'http://127.0.0.1:8000', changeOrigin: true, xfwd: true },
    },
  },
  build: {
    outDir: 'dist',
    chunkSizeWarningLimit: 2500,
    rollupOptions: {
      output: {
        manualChunks: {
          react: ['react', 'react-dom', 'zustand'],
          sandpack: ['@codesandbox/sandpack-react'],
          markdown: ['react-markdown', 'remark-gfm', 'remark-math', 'rehype-katex', 'katex'],
        },
      },
    },
  },
});
