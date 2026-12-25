// Shared by Vite dev/preview and the production server. Never bundled for browsers.
export function createChatProxy({ backendUrl = 'http://127.0.0.1:8000', apiKey = '', timeoutMs = 60000 } = {}) {
  const target = new URL('/v1/chat', backendUrl);
  if (!['http:', 'https:'].includes(target.protocol)) throw new Error('CHAT_BACKEND_URL must use HTTP(S)');

  return async function chatProxy(req, res, next) {
    if (new URL(req.url, 'http://localhost').pathname !== '/v1/chat') return next();
    const fail = (status, code, message, retryable = false) => {
      res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
      res.end(JSON.stringify({
        request_id: null, session_id: null, status: 'error', code, message,
        data: null, analysis: null, meta: {},
        error: { type: code, retryable, retry_after_seconds: null },
        disclaimer: '内容不构成任何投资建议。',
      }));
    };
    if (req.method !== 'POST') {
      res.setHeader('Allow', 'POST');
      return fail(405, 'METHOD_NOT_ALLOWED', '请使用 POST 请求。');
    }
    // Do not permit a different website to use this server's key through a browser.
    if (req.headers.origin) {
      let host;
      try { host = new URL(req.headers.origin).host; } catch { /* invalid origin */ }
      if (host !== req.headers.host) return fail(403, 'FORBIDDEN', '不允许跨站请求。');
    }
    if (!apiKey) return fail(503, 'PROXY_NOT_CONFIGURED', '服务端尚未配置 CHAT_API_KEY。');
    if (!req.headers['content-type']?.toLowerCase().startsWith('application/json')) {
      return fail(400, 'INVALID_ARGUMENT', '请使用 application/json。');
    }
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    const abort = () => { if (!res.writableEnded) controller.abort(); };
    res.on('close', abort);
    try {
      const chunks = [];
      let size = 0;
      for await (const chunk of req) {
        size += chunk.length;
        if (size > 32768) return fail(413, 'PAYLOAD_TOO_LARGE', '请求正文超出 32KB 上限。');
        chunks.push(chunk);
      }
      const upstream = await fetch(target, {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'X-API-Key': apiKey },
        body: Buffer.concat(chunks), signal: controller.signal, redirect: 'error',
      });
      const body = await upstream.text();
      let envelope;
      try { envelope = JSON.parse(body); } catch { /* safe error below */ }
      if (!envelope || typeof envelope.status !== 'string' || typeof envelope.code !== 'string' ||
          typeof envelope.message !== 'string') {
        return fail(502, 'INVALID_RESPONSE', '后端返回了无效响应。', true);
      }
      const headers = { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' };
      const retryAfter = upstream.headers.get('Retry-After');
      if (retryAfter) headers['Retry-After'] = retryAfter;
      res.writeHead(upstream.status, headers);
      res.end(body);
    } catch {
      if (res.destroyed) return;
      fail(controller.signal.aborted ? 504 : 502,
        controller.signal.aborted ? 'REQUEST_TIMEOUT' : 'BACKEND_UNAVAILABLE',
        controller.signal.aborted ? '后端请求超时，请重试。' : '无法连接后端服务，请稍后重试。', true);
    } finally {
      clearTimeout(timer);
      res.off('close', abort);
    }
  };
}
