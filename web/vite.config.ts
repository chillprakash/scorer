import { existsSync, readFileSync } from 'node:fs';
import vue from '@vitejs/plugin-vue';
import { defineConfig } from 'vite';

// Ports from the machine register: scorer/web 4821, scorer/api 4820.
export default defineConfig({
  plugins: [
    vue(),
    {
      // The latest eval results, for the dashboard's offline-quality panel.
      name: 'scorer-evals',
      configureServer(server) {
        server.middlewares.use('/evals.json', (_req, res) => {
          const f = new URL('../evals/results/latest.json', import.meta.url);
          res.setHeader('content-type', 'application/json');
          res.end(existsSync(f) ? readFileSync(f, 'utf8') : 'null');
        });
      },
    },
  ],
  server: { host: '0.0.0.0', port: 4821, // Other host names (e.g. a LAN or Tailscale name): SCORER_ALLOWED_HOSTS=myhost,.ts.net
           allowedHosts: process.env.SCORER_ALLOWED_HOSTS?.split(',') ?? [],
            strictPort: true, proxy: { '/v1': 'http://127.0.0.1:4820' } },
});
