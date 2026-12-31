import test from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { createId, createRequest, sendMessage } from '../src/api/chat.js';
import { createChatProxy } from '../server/chat-proxy.js';

const envelope = (request, updates = {}) => ({
  request_id: request.request_id, session_id: request.session_id,
  status: 'ok', code: 'OK', message: '查询完成',
  data: { kind: 'wallet_rank', items: [] }, analysis: null,
  meta: { as_of: '2026-11-09T00:00:00Z' }, error: null,
  disclaimer: '内容不构成任何投资建议。', ...updates,
});
const json = (value, status = 200, headers = {}) => new Response(JSON.stringify(value), { status, headers });

test('new questions have unique UUIDs and preserve the conversation', () => {
  const session = createId();
  const a = createRequest('  第一个问题  ', session);
  const b = createRequest('追问', session);
  assert.match(a.request_id, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  assert.equal(a.session_id, b.session_id);
  assert.notEqual(a.request_id, b.request_id);
  assert.equal(a.message, '第一个问题');
  assert.throws(() => createRequest(' ', session));
  assert.throws(() => createRequest('a'.repeat(4001), session));
});

test('browser uses /v1/chat and only contract fields; retry preserves exact body', async () => {
  const request = createRequest('最近30天最赚钱的钱包', createId());
  const bodies = [];
  const fetchImpl = async (url, options) => {
    assert.equal(url, '/v1/chat');
    assert.equal(options.method, 'POST');
    assert.deepEqual(options.headers, { 'Content-Type': 'application/json', 'Accept-Language': 'en' });
    bodies.push(options.body);
    return json(envelope(request));
  };
  await sendMessage(request, { fetchImpl });
  await sendMessage(request, { fetchImpl });
  assert.equal(bodies[0], bodies[1]);
  assert.deepEqual(Object.keys(JSON.parse(bodies[0])).sort(), ['message', 'request_id', 'session_id']);
});

for (const [status, code] of [
  ['ok', 'OK'], ['partial', 'PARTIAL_DATA'], ['partial', 'LLM_INVALID_JSON'],
  ['no_data', 'NO_DATA'], ['unknown', 'UNKNOWN_INTENT'], ['needs_clarification', 'NEEDS_CLARIFICATION'],
]) {
  test(`HTTP 200 business result ${code} is retained`, async () => {
    const request = createRequest('问题', createId());
    const value = envelope(request, { status, code });
    assert.deepEqual(await sendMessage(request, { fetchImpl: async () => json(value) }), value);
  });
}

for (const [status, code, retryable, expected] of [
  [400, 'INVALID_ARGUMENT', true, false], [401, 'UNAUTHORIZED', true, false],
  [403, 'FORBIDDEN', false, false], [409, 'IDEMPOTENCY_CONFLICT', true, false],
  [409, 'SESSION_BUSY', true, true], [429, 'RATE_LIMITED', true, true],
  [503, 'DB_UNAVAILABLE', true, true],
]) {
  test(`${status} ${code} follows retry rules`, async () => {
    const request = createRequest('问题', createId());
    const body = envelope(request, { status: 'error', code, error: { retryable, retry_after_seconds: 3 } });
    await assert.rejects(sendMessage(request, { fetchImpl: async () => json(body, status) }), (err) => {
      assert.equal(err.code, code);
      assert.equal(err.retryable, expected);
      assert.equal(err.retryAfter, 3);
      assert.deepEqual(err.response, body);
      return true;
    });
  });
}

test('rejects mismatched request IDs and invalid JSON', async () => {
  const request = createRequest('问题', createId());
  for (const response of [json(envelope(request, { request_id: createId() })), new Response('<html>error</html>')]) {
    await assert.rejects(sendMessage(request, { fetchImpl: async () => response }), { code: 'INVALID_RESPONSE' });
  }
});

test('network failures and deadlines are retryable without automatic retry', async () => {
  const request = createRequest('问题', createId());
  let calls = 0;
  await assert.rejects(sendMessage(request, { fetchImpl: async () => { calls++; throw new TypeError('offline'); } }), { code: 'NETWORK_ERROR', retryable: true });
  assert.equal(calls, 1);
  await assert.rejects(sendMessage(request, {
    timeoutMs: 5,
    fetchImpl: (_, { signal }) => new Promise((_, reject) => signal.addEventListener('abort', () => reject(signal.reason))),
  }), { code: 'REQUEST_TIMEOUT', retryable: true });
});

async function listen(t, handler) {
  const server = createServer(handler);
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  t.after(() => new Promise((resolve) => { server.close(resolve); server.closeAllConnections(); }));
  return `http://127.0.0.1:${server.address().port}`;
}

test('end to end: browser client → proxy → backend; inject key and preserve response/retry headers', async (t) => {
  const request = createRequest('最近30天最赚钱的5个钱包', createId());
  let hits = 0;
  const backend = await listen(t, async (req, res) => {
    hits++;
    assert.equal(req.url, '/v1/chat');
    assert.equal(req.headers['x-api-key'], 'test-server-secret');
    assert.equal(req.headers['accept-language'], 'en');
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    assert.deepEqual(JSON.parse(Buffer.concat(chunks)), request);
    res.writeHead(429, { 'Content-Type': 'application/json', 'Retry-After': '7' });
    res.end(JSON.stringify(envelope(request, {
      status: 'error', code: 'RATE_LIMITED', error: { retryable: true, retry_after_seconds: null },
    })));
  });
  const proxy = createChatProxy({ backendUrl: backend, apiKey: 'test-server-secret' });
  const frontend = await listen(t, (req, res) => proxy(req, res, () => res.writeHead(404).end()));
  const fetchImpl = (path, options) => fetch(frontend + path, options);
  for (let i = 0; i < 2; i++) {
    await assert.rejects(sendMessage(request, { fetchImpl }), { code: 'RATE_LIMITED', retryable: true, retryAfter: 7 });
  }
  assert.equal(hits, 2);
  const blocked = await fetch(frontend + '/v1/chat', {
    method: 'POST', headers: { Origin: 'https://other.example', 'Content-Type': 'application/json' }, body: '{}',
  });
  assert.equal(blocked.status, 403);
  assert.equal(hits, 2);
  assert.equal((await fetch(frontend + '/health/ready')).status, 404);
});

test('proxy passes only supported language codes and localizes its own errors', async (t) => {
  const languages = [];
  const backend = await listen(t, (req, res) => {
    languages.push(req.headers['accept-language']);
    res.end('invalid response');
  });
  const proxy = createChatProxy({ backendUrl: backend, apiKey: 'test-key', defaultLocale: 'zh' });
  const frontend = await listen(t, (req, res) => proxy(req, res, () => res.writeHead(404).end()));
  for (const requested of ['en', 'zh', 'unsupported']) {
    const result = await fetch(frontend + '/v1/chat', {
      method: 'POST', headers: { 'Content-Type': 'application/json', 'Accept-Language': requested }, body: '{}',
    });
    assert.equal(result.status, 502);
    const { message, disclaimer } = await result.json();
    for (const text of [message, disclaimer]) {
      assert.equal(/\p{Script=Han}/u.test(text), requested !== 'en');
    }
  }
  assert.deepEqual(languages, ['en', 'zh', 'zh']);
});

test('proxy rejects missing configuration, wrong methods, oversized payloads and invalid upstream responses', async (t) => {
  const unconfigured = createChatProxy();
  const noKey = await listen(t, (req, res) => unconfigured(req, res, () => res.writeHead(404).end()));
  assert.equal((await fetch(noKey + '/v1/chat')).status, 405);
  const result = await fetch(noKey + '/v1/chat', { method: 'POST' });
  assert.equal(result.status, 503);
  assert.equal((await result.json()).code, 'PROXY_NOT_CONFIGURED');

  const backend = await listen(t, (_, res) => res.end('<html>sensitive gateway error</html>'));
  const proxy = createChatProxy({ backendUrl: backend, apiKey: 'test-secret' });
  const frontend = await listen(t, (req, res) => proxy(req, res, () => res.writeHead(404).end()));
  const headers = { 'Content-Type': 'application/json' };
  assert.equal((await fetch(frontend + '/v1/chat', { method: 'POST', headers, body: 'x'.repeat(32769) })).status, 413);
  const invalid = await fetch(frontend + '/v1/chat', { method: 'POST', headers, body: '{}' });
  assert.equal(invalid.status, 502);
  assert.equal((await invalid.json()).code, 'INVALID_RESPONSE');
});
