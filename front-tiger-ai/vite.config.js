import { existsSync, readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { defineConfig, loadEnv } from 'vite';
import react from '@vitejs/plugin-react';
import { createChatProxy } from './server/chat-proxy.js';

export default defineConfig(({ mode }) => {
  const env = { ...loadEnv(mode, process.cwd(), ''), ...process.env };
  // Read the public question catalog at build time. Vite must not serve the backend directory.
  const agentDir = resolve(process.cwd(), '../backend-tiger-ai/smart_money_agent');
  const locale = env.AGENT_QUESTION_LOCALE ?? loadEnv(mode, agentDir, 'AGENT_QUESTION_LOCALE').AGENT_QUESTION_LOCALE ?? 'en';
  if (!['en', 'zh'].includes(locale)) throw new Error('AGENT_QUESTION_LOCALE must be en or zh');
  const catalogFile = resolve(agentDir, 'src/smart_money_agent/fixtures/questions.json');
  const define = { __QUESTION_LOCALE__: JSON.stringify(locale) };
  if (existsSync(catalogFile)) {
    const catalog = JSON.parse(readFileSync(catalogFile, 'utf8'));
    const questions = Array.from({ length: 13 }, (_, i) => {
      const question = catalog[`Q${i + 1}`]?.[locale];
      if (!question?.trim()) throw new Error(`Missing ${locale} text for Q${i + 1}`);
      return question;
    });
    define.__STANDARD_QUESTIONS__ = JSON.stringify(questions);
  }
  const installProxy = (server) => {
    server.middlewares.use(createChatProxy({
      backendUrl: env.CHAT_BACKEND_URL,
      apiKey: env.CHAT_API_KEY,
      defaultLocale: locale,
    }));
  };
  return {
    define,
    plugins: [react(), {
      name: 'smart-money-chat-proxy',
      transformIndexHtml: html => html.replace('<html lang="en">', `<html lang="${locale}">`),
      configureServer: installProxy,
      configurePreviewServer: installProxy,
    }],
    server: {
      port: 5173,
      host: true, // allow LAN access from a phone on the same network
    },
  };
});
