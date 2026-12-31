import { locale, zh } from '../locale.js';

const STATUSES = new Set(['ok', 'partial', 'no_data', 'unknown', 'needs_clarification', 'error']);

export class ChatError extends Error {
  constructor(message, { code, retryable = false, retryAfter = 0, response = null } = {}) {
    super(message);
    this.name = 'ChatError';
    Object.assign(this, { code, retryable, retryAfter, response });
  }
}

// Works when a phone opens the dev server over LAN HTTP, too.
export function createId() {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const hex = Array.from(bytes, (n) => n.toString(16).padStart(2, '0')).join('');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

export function createRequest(message, sessionId) {
  const text = message.trim();
  if (!text || [...text].length > 4000) {
    throw new ChatError(zh ? '请输入 1–4000 个字符的问题。' : 'Enter a question of 1–4,000 characters.', { code: 'INVALID_ARGUMENT' });
  }
  return { request_id: createId(), session_id: sessionId, message: text };
}

// Retries receive the original object so IDs and content remain unchanged.
export async function sendMessage(request, { fetchImpl = fetch, timeoutMs = 65000 } = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetchImpl('/v1/chat', {
      method: 'POST', headers: { 'Content-Type': 'application/json', 'Accept-Language': locale },
      body: JSON.stringify(request), signal: controller.signal,
    });
    let data;
    try {
      data = await res.json();
    } catch (err) {
      if (controller.signal.aborted) throw err;
      throw new ChatError(zh ? '服务返回了无法识别的响应，请重试。' : 'The service returned an unreadable response. Try again.', { code: 'INVALID_RESPONSE', retryable: true });
    }
    if (!data || !STATUSES.has(data.status) || typeof data.code !== 'string' ||
        typeof data.message !== 'string' ||
        (data.request_id != null && data.request_id !== request.request_id) ||
        (data.session_id != null && data.session_id !== request.session_id)) {
      throw new ChatError(zh ? '服务响应格式或会话标识不匹配。' : 'The response format or session ID did not match.', { code: 'INVALID_RESPONSE', retryable: true });
    }
    const retryAfter = Math.max(0, Number(data.error?.retry_after_seconds ?? res.headers.get('Retry-After')) || 0);
    if (!res.ok || data.status === 'error') {
      const forbiddenRetry = [400, 401, 403, 413].includes(res.status) || data.code === 'IDEMPOTENCY_CONFLICT';
      throw new ChatError(data.message, {
        code: data.code, retryable: !forbiddenRetry && data.error?.retryable === true,
        retryAfter, response: data,
      });
    }
    return data;
  } catch (err) {
    if (err instanceof ChatError) throw err;
    throw new ChatError(controller.signal.aborted
      ? (zh ? '请求超时，可使用原请求重试。' : 'The request timed out. You can retry it.')
      : (zh ? '无法连接服务，请检查网络后重试。' : 'Unable to connect. Check your network and try again.'), {
      code: controller.signal.aborted ? 'REQUEST_TIMEOUT' : 'NETWORK_ERROR', retryable: true,
    });
  } finally {
    clearTimeout(timer);
  }
}
