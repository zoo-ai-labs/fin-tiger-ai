// Shared by Vite dev/preview and the production server. Never bundled for browsers.
const errors = {
  METHOD_NOT_ALLOWED: { en: 'Please use POST.', zh: '请使用 POST 请求。' },
  FORBIDDEN: { en: 'Cross-site requests are not allowed.', zh: '不允许跨站请求。' },
  PROXY_NOT_CONFIGURED: { en: 'The server is missing its chat API key.', zh: '服务端尚未配置 CHAT_API_KEY。' },
  INVALID_ARGUMENT: { en: 'Please use application/json.', zh: '请使用 application/json。' },
  PAYLOAD_TOO_LARGE: { en: 'The request exceeds the 32 KB limit.', zh: '请求正文超出 32KB 上限。' },
  INVALID_RESPONSE: { en: 'The server returned an invalid response.', zh: '后端返回了无效响应。' },
  REQUEST_TIMEOUT: { en: 'The server timed out. Try again.', zh: '后端请求超时，请重试。' },
  BACKEND_UNAVAILABLE: { en: 'Cannot connect to the service. Try again later.', zh: '无法连接后端服务，请稍后重试。' },
};

export function createChatProxy({ backendUrl = 'http://127.0.0.1:8000', apiKey = '', timeoutMs = 60000, defaultLocale = 'en' } = {}) {
  const target = new URL('/v1/chat', backendUrl);
  if (!['http:', 'https:'].includes(target.protocol)) throw new Error('CHAT_BACKEND_URL must use HTTP(S)');
  if (!['en', 'zh'].includes(defaultLocale)) throw new Error('AGENT_QUESTION_LOCALE must be en or zh');

  return async function chatProxy(req, res, next) {
    if (new URL(req.url, 'http://localhost').pathname !== '/v1/chat') return next();
    const requested = req.headers['accept-language'];
    const locale = ['en', 'zh'].includes(requested) ? requested : defaultLocale;
    const fail = (status, code, retryable = false) => {
      res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
      res.end(JSON.stringify({
        request_id: null, session_id: null, status: 'error', code, message: errors[code][locale],
        data: null, analysis: null, meta: {},
        error: { type: code, retryable, retry_after_seconds: null },
        disclaimer: locale === 'zh' ? '内容不构成任何投资建议。' : 'This information is not investment advice.',
      }));
    };
    if (req.method !== 'POST') {
      res.setHeader('Allow', 'POST');
      return fail(405, 'METHOD_NOT_ALLOWED');
    }
    // Do not permit a different website to use this server's key through a browser.
    if (req.headers.origin) {
      let host;
      try { host = new URL(req.headers.origin).host; } catch { /* invalid origin */ }
      if (host !== req.headers.host) return fail(403, 'FORBIDDEN');
    }
    if (!apiKey) return fail(503, 'PROXY_NOT_CONFIGURED');
    if (!req.headers['content-type']?.toLowerCase().startsWith('application/json')) {
      return fail(400, 'INVALID_ARGUMENT');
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
        if (size > 32768) return fail(413, 'PAYLOAD_TOO_LARGE');
        chunks.push(chunk);
      }
      const upstream = await fetch(target, {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'X-API-Key': apiKey, 'Accept-Language': locale },
        body: Buffer.concat(chunks), signal: controller.signal, redirect: 'error',
      });
      const body = await upstream.text();
      let envelope;
      try { envelope = JSON.parse(body); } catch { /* safe error below */ }
      if (!envelope || typeof envelope.status !== 'string' || typeof envelope.code !== 'string' ||
          typeof envelope.message !== 'string') {
        return fail(502, 'INVALID_RESPONSE', true);
      }
      const headers = { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' };
      const retryAfter = upstream.headers.get('Retry-After');
      if (retryAfter) headers['Retry-After'] = retryAfter;
      res.writeHead(upstream.status, headers);
      res.end(body);
    } catch {
      if (res.destroyed) return;
      fail(controller.signal.aborted ? 504 : 502,
        controller.signal.aborted ? 'REQUEST_TIMEOUT' : 'BACKEND_UNAVAILABLE', true);
    } finally {
      clearTimeout(timer);
      res.off('close', abort);
    }
  };
}
