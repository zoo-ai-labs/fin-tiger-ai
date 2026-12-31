import { useEffect, useRef, useState } from 'react';
import TypingIndicator from './TypingIndicator.jsx';
import ChatResult from './ChatResult.jsx';
import { zh } from '../locale.js';
import './MessageList.css';

function RetryButton({ retryAt, pending, onRetry }) {
  const [seconds, setSeconds] = useState(() => Math.max(0, Math.ceil((retryAt - Date.now()) / 1000)));
  useEffect(() => {
    const timer = setInterval(() => setSeconds(Math.max(0, Math.ceil((retryAt - Date.now()) / 1000))), 500);
    return () => clearInterval(timer);
  }, [retryAt]);
  return <button className="retry-button" type="button" disabled={pending || seconds > 0} onClick={onRetry}>
    {seconds > 0
      ? (zh ? `${seconds} 秒后可重试` : `Retry in ${seconds}s`)
      : (zh ? '重试此请求' : 'Retry')}
  </button>;
}

export default function MessageList({ messages, pending, onRetry }) {
  const endRef = useRef(null);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' });
  }, [messages, pending]);

  return (
    <div className="messages" role="log" aria-label={zh ? '对话消息' : 'Chat messages'} aria-live="polite" aria-busy={pending}>
      {messages.map((m) => (
        <div key={m.id} className={'msg msg--' + m.role}>
          <div className={'bubble' + (m.error ? ' bubble--error' : '')}>
            {m.response ? <ChatResult result={m.response} /> : <>
              {m.text}{m.code && <small className="result__meta"> · {m.code}</small>}
            </>}
            {m.retryAt != null && <RetryButton retryAt={m.retryAt} pending={pending} onRetry={onRetry} />}
          </div>
        </div>
      ))}
      {pending && <TypingIndicator />}
      <div ref={endRef} />
    </div>
  );
}
