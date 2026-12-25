import './BrandBar.css';

export default function BrandBar({ compact }) {
  return (
    <div className={'brand' + (compact ? ' brand--compact' : '')}>
      <span className="brand__dot" />
      <span className="brand__name">FinTiger AI</span>
    </div>
  );
}
