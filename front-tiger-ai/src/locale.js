// Vite selects the language at build time. Plain Node imports default to English.
export const locale = typeof __QUESTION_LOCALE__ === 'undefined' ? 'en' : __QUESTION_LOCALE__;
export const zh = locale === 'zh';

// Keep the original three shortcuts available in standalone frontend source builds.
const shortcuts = [
  { en: 'What are the addresses of the top 8 Solana wallets by realized PnL over the last 30 days?', zh: '最近30天Solana已实现盈亏TOP8的钱包地址？' },
  { en: 'What are the addresses of the top 8 Solana wallets by realized PnL over the last 180 days?', zh: '最近180天Solana已实现盈亏TOP8的钱包地址？' },
  { en: 'What are the addresses of the top 3 Solana wallets by win rate over the last 30 days?', zh: '最近30天Solana胜率TOP3的钱包地址？' },
];
export const suggestions = typeof __STANDARD_QUESTIONS__ === 'undefined'
  ? shortcuts.map(item => item[locale])
  : __STANDARD_QUESTIONS__;
