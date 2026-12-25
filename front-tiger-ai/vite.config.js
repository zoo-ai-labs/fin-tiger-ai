import { defineConfig, loadEnv } from 'vite';
import react from '@vitejs/plugin-react';
import { createChatProxy } from './server/chat-proxy.js';

export default defineConfig(({ mode }) => {
  const env = { ...loadEnv(mode, process.cwd(), ''), ...process.env };
  const installProxy = (server) => {
    server.middlewares.use(createChatProxy({
      backendUrl: env.CHAT_BACKEND_URL,
      apiKey: env.CHAT_API_KEY,
    }));
  };
  return {
    plugins: [react(), {
      name: 'smart-money-chat-proxy',
      configureServer: installProxy,
      configurePreviewServer: installProxy,
    }],
    server: {
      port: 5173,
      host: true, // allow LAN access from a phone on the same network
    },
  };
});
