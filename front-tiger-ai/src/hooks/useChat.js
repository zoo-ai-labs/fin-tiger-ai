import { useCallback, useRef, useState } from 'react';
import { createId, createRequest, sendMessage } from '../api/chat.js';

export function useChat() {
  const [messages, setMessages] = useState([]);
  const [pending, setPending] = useState(false);
  const sessionRef = useRef(null);
  const pendingRef = useRef(false);
  const retryRef = useRef(null);

  const execute = useCallback(async (request, replyId) => {
    pendingRef.current = true;
    retryRef.current = null;
    setPending(true);
    setMessages((prev) => prev.filter((m) => m.id !== replyId).map((m) => ({ ...m, retryAt: null })));
    try {
      const response = await sendMessage(request);
      setMessages((prev) => [...prev, { id: replyId, role: 'assistant', response }]);
    } catch (err) {
      const retryAt = err.retryable ? Date.now() + err.retryAfter * 1000 : null;
      if (retryAt !== null) retryRef.current = { request, replyId, retryAt };
      setMessages((prev) => [...prev, {
        id: replyId, role: 'assistant', text: err.message, code: err.code,
        response: err.response, error: true, retryAt,
      }]);
    } finally {
      pendingRef.current = false;
      setPending(false);
    }
  }, []);

  const send = useCallback((raw) => {
    if (!raw?.trim() || pendingRef.current) return;
    sessionRef.current ??= createId();
    let request;
    try { request = createRequest(raw, sessionRef.current); }
    catch (err) {
      setMessages((prev) => [...prev, { id: createId(), role: 'assistant', text: err.message, error: true }]);
      return;
    }
    setMessages((prev) => [...prev, { id: request.request_id, role: 'user', text: request.message }]);
    return execute(request, `${request.request_id}-reply`);
  }, [execute]);

  const retry = useCallback(() => {
    const last = retryRef.current;
    if (!last || pendingRef.current || Date.now() < last.retryAt) return;
    return execute(last.request, last.replyId);
  }, [execute]);

  const newChat = useCallback(() => {
    if (pendingRef.current) return;
    sessionRef.current = null;
    retryRef.current = null;
    setMessages([]);
  }, []);

  return { messages, pending, send, retry, newChat };
}
