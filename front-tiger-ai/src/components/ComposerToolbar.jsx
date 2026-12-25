import { ChevronDown, Trade, Brain, Expand, Clock, ArrowUp } from './icons.jsx';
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
          Trade
        </button>
        <button className="round" type="button" aria-label="Reasoning">
          <Brain />
        </button>
        <button className="round round--square" type="button" aria-label="Open in new tab">
          <Expand />
        </button>
        <button className="round" type="button" aria-label="History">
          <Clock />
        </button>
      </div>

      <button
        className={'send' + (canSend ? ' send--on' : '')}
        type="button"
        aria-label="Send"
        disabled={!canSend}
        onClick={onSubmit}
      >
        <ArrowUp />
      </button>
    </div>
  );
}
