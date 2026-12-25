import test from 'node:test';
import assert from 'node:assert/strict';
import { createServer as createHttpServer } from 'node:http';
import { spawn } from 'node:child_process';
import { createServer, preview } from 'vite';

test('dev, preview and production entrypoints serve the UI and forward authenticated chat', { timeout: 15000 }, async (t) => {
  const secret = 'entrypoint-test-secret';
  let hits = 0;
  const backend = createHttpServer(async (req, res) => {
    hits++;
    assert.equal(req.headers['x-api-key'], secret);
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    const request = JSON.parse(Buffer.concat(chunks));
    res.setHeader('Content-Type', 'application/json');
    res.end(JSON.stringify({ ...request, status: 'ok', code: 'OK', message: '后端已连接', data: null, analysis: null }));
  });
  await new Promise((resolve) => backend.listen(0, '127.0.0.1', resolve));
  t.after(() => new Promise((resolve) => { backend.close(resolve); backend.closeAllConnections(); }));
  const backendUrl = `http://127.0.0.1:${backend.address().port}`;
  const original = { backend: process.env.CHAT_BACKEND_URL, key: process.env.CHAT_API_KEY };
  Object.assign(process.env, { CHAT_BACKEND_URL: backendUrl, CHAT_API_KEY: secret });
  t.after(() => {
    for (const [name, value] of [['CHAT_BACKEND_URL', original.backend], ['CHAT_API_KEY', original.key]]) {
      if (value === undefined) delete process.env[name]; else process.env[name] = value;
    }
  });

  const verify = async (url) => {
    const page = await fetch(url);
    assert.equal(page.status, 200);
    const html = await page.text();
    assert.ok(html.includes('<div id="root">'));
    assert.ok(!html.includes(secret));
    const response = await fetch(url + '/v1/chat', {
      method: 'POST', headers: { 'Content-Type': 'application/json', Origin: url },
      body: JSON.stringify({ request_id: 'request', session_id: 'session', message: '问题' }),
    });
    assert.equal(response.status, 200);
    const text = await response.text();
    assert.ok(text.includes('后端已连接'));
    assert.ok(!text.includes(secret));
  };

  const dev = await createServer({
    server: { host: '127.0.0.1', port: 0, hmr: false, watch: null },
    optimizeDeps: { noDiscovery: true, include: [] }, logLevel: 'silent',
  });
  t.after(async () => { dev.httpServer.closeAllConnections(); await dev.close(); });
  await dev.listen();
  await verify(`http://127.0.0.1:${dev.httpServer.address().port}`);

  const built = await preview({ preview: { host: '127.0.0.1', port: 0 }, logLevel: 'silent' });
  t.after(() => new Promise((resolve) => { built.httpServer.close(resolve); built.httpServer.closeAllConnections(); }));
  await verify(`http://127.0.0.1:${built.httpServer.address().port}`);

  const child = spawn(process.execPath, ['server/index.js'], {
    env: { ...process.env, HOST: '127.0.0.1', PORT: '0' }, stdio: ['ignore', 'pipe', 'pipe'],
  });
  t.after(() => { child.kill(); });
  const production = await new Promise((resolve, reject) => {
    child.once('error', reject);
    child.once('exit', (code) => reject(new Error(`Production server exited: ${code}`)));
    child.stdout.on('data', (chunk) => {
      const match = chunk.toString().match(/http:\/\/127\.0\.0\.1:\d+/);
      if (match) resolve(match[0]);
    });
  });
  await verify(production);
  assert.equal((await fetch(production + '/health/ready')).status, 404);
  assert.equal((await fetch(production + '/.env.local')).status, 404);
  assert.equal(hits, 3);
});
