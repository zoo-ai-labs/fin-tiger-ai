import { useState } from 'react';
import BrandBar from './components/BrandBar.jsx';
import MessageList from './components/MessageList.jsx';
import Composer from './components/Composer.jsx';
import SuggestionChips from './components/SuggestionChips.jsx';
import { useChat } from './hooks/useChat.js';
import { suggestions, zh } from './locale.js';
import './App.css';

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
        }}>{zh ? '新对话' : 'New chat'}</button>}

        {started && <MessageList messages={messages} pending={pending} onRetry={retry} />}

        <div className={'hero' + (started ? ' hero--pushed' : '')}>
          {!started && (
            <h1 className="hero__title">
              {zh ? '今日热门话题' : <>What&apos;s Trending<br />Today?</>}
            </h1>
          )}

          <Composer value={draft} onChange={setDraft} onSubmit={submit} pending={pending} />

          {!started && <SuggestionChips items={suggestions} onPick={send} />}
        </div>
      </div>
    </div>
  );
}
