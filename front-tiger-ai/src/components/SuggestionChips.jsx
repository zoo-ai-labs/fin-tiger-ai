import { zh } from '../locale.js';
import './SuggestionChips.css';

export default function SuggestionChips({ items, onPick }) {
  return (
    <div className="chips">
      {items.slice(0, 3).map((t) => (
        <button key={t} className="chip" type="button" onClick={() => onPick(t)}>
          {t}
        </button>
      ))}
      {items.length > 3 && <details className="examples">
        <summary>{zh ? '更多示例问题' : 'More example questions'}</summary>
        {items.slice(3).map((text) => (
          <button key={text} type="button" onClick={() => onPick(text)}>{text}</button>
        ))}
      </details>}
    </div>
  );
}
