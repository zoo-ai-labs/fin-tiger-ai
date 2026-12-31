import test from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';
import react from '@vitejs/plugin-react';

test('win-rate ranking renders SQL-certified percentages and preserves server results', async (t) => {
  const vite = await createServer({ configFile: false, define: { __QUESTION_LOCALE__: '"zh"' }, plugins: [react()],
    server: { host: '127.0.0.1', middlewareMode: true, hmr: false, watch: null }, appType: 'custom' });
  t.after(() => vite.close());
  const { default: ChatResult } = await vite.ssrLoadModule('/src/components/ChatResult.jsx');
  const address = '11111111111111111111111111111111';
  const item = { rank: 1, wallet_address: address, explorer_url: `https://explorer.solana.com/address/${address}`,
    win_rate: '0.66666666666666666667', win_rate_percent: '66.67', pnl_sol: '-20', roi: '-0.2',
    trade_count: 3, closed_trades: 3, risk_codes: ['SMALL_SAMPLE'] };
  const base = { status: 'ok', code: 'OK', scenario: 'top_win_rate',
    data: { kind: 'wallet_rank', items: [item] }, meta: { window_days: 30 } };
  const render = (changes = {}) => renderToStaticMarkup(React.createElement(ChatResult, { result: { ...base, ...changes } }));
  await t.test('three columns, percentage from SQL, small-sample notice and plain address text', () => {
    const html = render();
    assert.equal((html.match(/<th\b/g) || []).length, 3);
    for (const value of ['最近30天钱包胜率排名', '排名', '钱包地址', '>胜率<', '66.67%', '样本较少', '历史胜率不代表未来表现', address]) assert.ok(html.includes(value), value);
    assert.doesNotMatch(html, /盈亏金额|ROI|交易数|0\.666666|>-20<|<a\b|href=|explorer\.solana\.com/);
    assert.equal((html.match(/<tbody><tr/g) || []).length, 1);
  });
  await t.test('supports 100%, zero, null and 180-day titles without inventing percentages', () => {
    for (const [value, expected] of [['100.00', '100%'], ['0.00', '0%'], [null, '—']]) {
      const html = render({ meta: { window_days: 180 }, data: { kind: 'wallet_rank', items: [{ ...item, win_rate_percent: value, risk_codes: [] }] } });
      assert.ok(html.includes(expected));
      assert.ok(html.includes('最近180天钱包胜率排名'));
      assert.doesNotMatch(html, /样本较少/);
    }
  });
  await t.test('does not hide partial failures or render no-data as a successful table', () => {
    assert.ok(render({ status: 'partial', code: 'MODEL_TIMEOUT', message: '仅展示原始数据' }).includes('MODEL_TIMEOUT'));
    const html = render({ status: 'no_data', code: 'NO_DATA', message: '没有匹配数据', data: { kind: 'wallet_rank', items: [] } });
    assert.ok(html.includes('NO_DATA'));
    assert.doesNotMatch(html, /<table/);
  });
  await t.test('keeps server order and displays all addresses as text', () => {
    const second = { ...item, wallet_address: '22222222222222222222222222222222', rank: 2, explorer_url: 'https://evil.example' };
    const html = render({ data: { kind: 'wallet_rank', items: [item, second] } });
    assert.ok(html.indexOf(address) < html.indexOf(second.wallet_address));
    assert.doesNotMatch(html, /<a\b|href=|evil\.example|explorer\.solana\.com/);
  });
});
