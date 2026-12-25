/* Inline SVG icons — keeps the bundle free of an icon dependency. */

const base = {
  fill: 'none',
  stroke: 'currentColor',
  strokeLinecap: 'round',
  strokeLinejoin: 'round',
};

export function ChevronDown({ size = 12, ...rest }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" strokeWidth="2.4" {...base} {...rest}>
      <path d="M6 9l6 6 6-6" />
    </svg>
  );
}

export function Trade({ size = 13, ...rest }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" strokeWidth="2" {...base} {...rest}>
      <path d="M7 16V4m0 0L3 8m4-4l4 4" />
      <path d="M17 8v12m0 0l4-4m-4 4l-4-4" />
    </svg>
  );
}

export function Brain({ size = 15, ...rest }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" strokeWidth="1.8" {...base} {...rest}>
      <path d="M12 4a3 3 0 0 0-3 3 3 3 0 0 0-3 3 3 3 0 0 0 1 2.2V15a3 3 0 0 0 3 3h1V4z" />
      <path d="M12 4a3 3 0 0 1 3 3 3 3 0 0 1 3 3 3 3 0 0 1-1 2.2V15a3 3 0 0 1-3 3h-1V4z" />
    </svg>
  );
}

export function Expand({ size = 13, ...rest }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" strokeWidth="2" {...base} {...rest}>
      <path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6" />
      <path d="M15 3h6v6" />
      <path d="M10 14L21 3" />
    </svg>
  );
}

export function Clock({ size = 14, ...rest }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" strokeWidth="2" {...base} {...rest}>
      <circle cx="12" cy="12" r="9" />
      <path d="M12 7v5l3 2" />
    </svg>
  );
}

export function ArrowUp({ size = 17, ...rest }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" strokeWidth="2.6" {...base} {...rest}>
      <path d="M12 19V5" />
      <path d="M5 12l7-7 7 7" />
    </svg>
  );
}
