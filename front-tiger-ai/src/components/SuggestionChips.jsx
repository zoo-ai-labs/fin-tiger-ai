import './SuggestionChips.css';

export default function SuggestionChips({ items, onPick }) {
  return (
    <div className="chips">
      {items.map((t) => (
        <button key={t} className="chip" type="button" onClick={() => onPick(t)}>
          {t}
        </button>
      ))}
    </div>
  );
}
