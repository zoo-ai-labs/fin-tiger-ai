import { ChevronDown, Trade, Brain, Expand, Clock, ArrowUp } from './icons.jsx';
import { zh } from '../locale.js';
import './ComposerToolbar.css';

export default function ComposerToolbar({ canSend, onSubmit }) {
  return (
    <div className="toolbar">
      <div className="toolbar__left">
        <button className="pill pill--model" type="button">
          <span className="pill__avatar" />
          <span>v1</span>
          <ChevronDown className="pill__chevron" />
        </button>
        <button className="pill" type="button">
          <Trade />
          {zh ? '交易' : 'Trade'}
        </button>
        <button className="round" type="button" aria-label={zh ? '推理' : 'Reasoning'}>
          <Brain />
        </button>
        <button className="round round--square" type="button" aria-label={zh ? '在新标签页中打开' : 'Open in new tab'}>
          <Expand />
        </button>
        <button className="round" type="button" aria-label={zh ? '历史记录' : 'History'}>
          <Clock />
        </button>
      </div>

      <button
        className={'send' + (canSend ? ' send--on' : '')}
        type="button"
        aria-label={zh ? '发送' : 'Send'}
        disabled={!canSend}
        onClick={onSubmit}
      >
        <ArrowUp />
      </button>
    </div>
  );
}
