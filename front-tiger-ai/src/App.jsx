import { useState } from 'react';
import BrandBar from './components/BrandBar.jsx';
import MessageList from './components/MessageList.jsx';
import Composer from './components/Composer.jsx';
import SuggestionChips from './components/SuggestionChips.jsx';
import { useChat } from './hooks/useChat.js';
import './App.css';

const SUGGESTIONS = ['最近30天Solana已实现盈亏TOP8的钱包地址？', '最近180天Solana已实现盈亏TOP8的钱包地址？', '最近30天Solana胜率TOP3的钱包地址？'];

export default function App() {
  const { messages, pending, send, retry, newChat } = useChat();
  const [draft, setDraft] = useState('');
  const started = messages.length > 0 || pending;

  const submit = () => {
    if (!draft.trim() || pending) return;
    send(draft);
    setDraft('');
  };

  return (
    <div className="app">
      <div className="app-shell">
        <BrandBar compact={started} />
        {started && <button className="new-chat" type="button" disabled={pending} onClick={() => {
          newChat();
          setDraft('');
        }}>新对话</button>}

        {started && <MessageList messages={messages} pending={pending} onRetry={retry} />}

        <div className={'hero' + (started ? ' hero--pushed' : '')}>
          {!started && (
            <h1 className="hero__title">
              What&apos;s Trending
              <br />
              Today?
            </h1>
          )}

          <Composer value={draft} onChange={setDraft} onSubmit={submit} pending={pending} />

          {!started && <SuggestionChips items={SUGGESTIONS} onPick={send} />}
        </div>
      </div>
    </div>
  );
}
