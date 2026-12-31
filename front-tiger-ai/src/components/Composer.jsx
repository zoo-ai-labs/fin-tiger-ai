import { useRef } from 'react';
import ComposerToolbar from './ComposerToolbar.jsx';
import { zh } from '../locale.js';
import './Composer.css';

export default function Composer({ value, onChange, onSubmit, pending }) {
  const inputRef = useRef(null);
  const canSend = value.trim().length > 0 && !pending;

  const handleKeyDown = (e) => {
    if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
      e.preventDefault();
      onSubmit();
    }
  };

  return (
    <div className="composer">
      <input
        ref={inputRef}
        className="composer__input"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={handleKeyDown}
        placeholder={zh ? '向 FinTiger AI 提问' : 'Ask FinTiger AI'}
        spellCheck="false"
        autoComplete="off"
      />
      <ComposerToolbar canSend={canSend} onSubmit={onSubmit} />
    </div>
  );
}
