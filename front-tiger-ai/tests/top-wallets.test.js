import test from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';
import react from '@vitejs/plugin-react';

test('top-wallet results show only the requested business columns without affecting watchlists', async (t) => {
  const vite = await createServer({ configFile: false, define: { __QUESTION_LOCALE__: '"zh"' }, plugins: [react()],
    server: { host: '127.0.0.1', middlewareMode: true, hmr: false, watch: null }, appType: 'custom' });
  t.after(() => vite.close());
  const { default: ChatResult, formatAmount } = await vite.ssrLoadModule('/src/components/ChatResult.jsx');
  const address = '11111111111111111111111111111111';
  const item = { rank: 1, wallet_address: address, explorer_url: `https://explorer.solana.com/address/${address}`,
    pnl_sol: '420.000000000000', roi: '0.42', win_rate: '0.58', trade_count: 70, closed_trades: 50,
    token_count: 34, data_coverage: '1', reasons: ['HIDDEN_REASON'], risk_codes: ['HIDDEN_RISK'],
    features: [{ name: 'HIDDEN_FEATURE', value: '9' }] };
  const base = { status: 'ok', code: 'OK', scenario: 'top_wallets', message: '已返回经过SQL核验的结果。',
    data: { kind: 'wallet_rank', items: [item] }, analysis: { summary: 'HIDDEN_ANALYSIS' },
    meta: { window_days: 30, as_of: '2026-11-16T00:00:00Z' }, disclaimer: '内容不构成任何投资建议。' };
  const render = (updates = {}) => renderToStaticMarkup(React.createElement(ChatResult, { result: { ...base, ...updates } }));

  for (const window of [30, 180]) {
    await t.test(`${window}D ranking has exactly three columns and no extra metrics`, () => {
      const html = render({ meta: { ...base.meta, window_days: window } });
      assert.ok(html.includes(`最近${window}天钱包盈亏排名`));
      assert.equal((html.match(/<th\b/g) || []).length, 3);
      for (const text of ['排名', '钱包地址', '盈亏金额（SOL）', address, '>420<', '内容不构成任何投资建议。']) assert.ok(html.includes(text), text);
      assert.doesNotMatch(html, /ROI|胜率|交易数|代币数|数据覆盖率|已平仓交易|入选原因|风险提示|HIDDEN_|证据解读|数据时间|时间窗|已返回经过SQL核验/);
      assert.doesNotMatch(html, /420\.000/);
      assert.doesNotMatch(html, /<a\b|href=|explorer\.solana\.com/);
      assert.ok(html.includes(`<span>${address}</span>`));
    });
  }
  await t.test('amount formatting preserves all significant decimal digits and nulls', () => {
    for (const [input, expected] of [
      ['123456789012345678.123456789000', '123456789012345678.123456789'],
      ['-12.340000000000', '-12.34'], ['0.000000000001', '0.000000000001'],
      ['1000', '1000'], ['-0.000', '0'], [null, '—'],
    ]) assert.equal(formatAmount(input), expected);
    const html = render({ data: { kind: 'wallet_rank', items: [{ ...item, pnl_sol: '123456789012345678.123456789000' }] } });
    assert.ok(html.includes('123456789012345678.123456789'));
  });
  await t.test('uses server order/rank and never synthesizes missing wallets', () => {
    const second = { ...item, wallet_address: '22222222222222222222222222222222', rank: 2, pnl_sol: '-1.230000000000' };
    const html = render({ data: { kind: 'wallet_rank', items: [item, second] } });
    assert.equal((html.match(/<tr\b/g) || []).length, 3);
    assert.ok(html.indexOf(address) < html.indexOf(second.wallet_address));
    assert.ok(html.includes('>-1.23<'));
  });
  await t.test('Q9 legacy wallet_rank uses four metrics and hides auxiliary data', () => {
    const html = render({ scenario: 'diverse_watchlist', analysis: null });
    assert.doesNotMatch(html, /top-wallet-table|<a\b|href=|↗/);
    assert.ok(html.includes(`<span>${address}</span>`));
    assert.equal((html.match(/scope="col"/g)||[]).length,6);
    for (const text of ['ROI', '胜率', '交易次数']) assert.ok(html.includes(text), text);
    assert.doesNotMatch(html, /数据时间|<time\b|2026-11-16T00:00:00Z/);
    assert.doesNotMatch(html,/HIDDEN_|已平仓交易|代币数|数据覆盖率/);
  });
  await t.test('errors and partial results remain explicit; addresses stay plain text', () => {
    assert.ok(render({ status: 'partial', code: 'MODEL_TIMEOUT', message: '仅展示原始数据' }).includes('MODEL_TIMEOUT'));
    const error = render({ status: 'error', code: 'DB_UNAVAILABLE' });
    assert.ok(error.includes('DB_UNAVAILABLE'));
    assert.doesNotMatch(error, /top-wallet-table/);
    assert.doesNotMatch(render({ data: { kind: 'wallet_rank', items: [{ ...item, explorer_url: 'javascript:alert(1)' }] } }), /javascript:/);
  });
});
