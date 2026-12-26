import { defineConfig } from 'vite';
import { resolve } from 'path';

export default defineConfig({
  base: './',
  build: {
    outDir: resolve(__dirname, '../internal/server/webdist'),
    emptyOutDir: true,
    minify: 'esbuild',
    rollupOptions: {
      input: {
        island: resolve(__dirname, 'island.html'),
        settings: resolve(__dirname, 'settings.html'),
      },
    },
  },
});
