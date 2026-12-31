import { createServer } from 'node:http';
import { readFile } from 'node:fs/promises';
import { resolve, extname, sep } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createChatProxy } from './chat-proxy.js';

const root = fileURLToPath(new URL('../', import.meta.url));
// Node 22 loads dotenv files without requiring a runtime dependency.
const provided = { ...process.env };
for (const name of ['.env.production.local', '.env.production', '.env.local', '.env']) {
  try { process.loadEnvFile(resolve(root, name)); }
  catch (err) { if (err.code !== 'ENOENT') throw err; }
}
Object.assign(process.env, provided);
const dist = resolve(root, 'dist');
const proxy = createChatProxy({
  backendUrl: process.env.CHAT_BACKEND_URL,
  apiKey: process.env.CHAT_API_KEY,
  defaultLocale: process.env.AGENT_QUESTION_LOCALE,
});
const types = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.svg': 'image/svg+xml', '.png': 'image/png', '.ico': 'image/x-icon' };

const server = createServer((req, res) => {
  proxy(req, res, async () => {
    try {
      const path = decodeURIComponent(new URL(req.url, 'http://localhost').pathname);
      if (!['GET', 'HEAD'].includes(req.method) || path.startsWith('/v1/') || path.startsWith('/health/')) {
        res.writeHead(404).end();
        return;
      }
      const file = resolve(dist, '.' + (path === '/' ? '/index.html' : path));
      if (!file.startsWith(dist + sep)) { res.writeHead(403).end(); return; }
      const body = await readFile(file);
      res.writeHead(200, {
        'Content-Type': types[extname(file)] || 'application/octet-stream',
        'X-Content-Type-Options': 'nosniff',
      });
      res.end(req.method === 'HEAD' ? undefined : body);
    } catch {
      res.writeHead(404).end();
    }
  }).catch(() => { if (!res.headersSent) res.writeHead(500); res.end(); });
});
const host = process.env.HOST || '127.0.0.1';
const port = Number(process.env.PORT || 5173);
server.listen(port, host, () => console.log(`Chatbot listening on http://${host}:${server.address().port}`));
