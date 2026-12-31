import test from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';
import react from '@vitejs/plugin-react';

test('Q6 puts two conclusions before its four-metric table', async (t) => {
  const vite = await createServer({ configFile: false, define: { __QUESTION_LOCALE__: '"zh"' }, plugins: [react()],
    server: { host: '127.0.0.1', middlewareMode: true, hmr: false, watch: null }, appType: 'custom' });
  t.after(() => vite.close());
  const { default: ChatResult } = await vite.ssrLoadModule('/src/components/ChatResult.jsx');
  const addresses = ['11111111111111111111111111111111', '22222222222222222222222222222222'];
  const items = addresses.map((wallet_address, i) => ({ rank: i+1, wallet_address,
    pnl_sol: i ? '200.000000000000' : '300.000000000000', roi: '0.3', win_rate: '0.8',
    roi_percent: i ? '20.00' : '30.00', win_rate_percent: i ? '90.00' : '80.00', trade_count: i ? 60 : 30,
    selection_score: 'PRIVATE_SCORE', style_description: 'PROFILE_SHOULD_NOT_RENDER', features: [] }));
  const summary = '钱包2的胜率最高，钱包1的PnL最高。钱包1的ROI最高，钱包2的交易次数最多。';
  const base = { status: 'ok', code: 'OK', scenario: 'diverse_wallets', message: '已返回经过SQL核验的结果。',
    data: { kind: 'diverse_wallets', items }, analysis: { summary }, meta: { window_days: 30 } };
  const render = (changes={}) => renderToStaticMarkup(React.createElement(ChatResult, { result: { ...base, ...changes } }));
  await t.test('conclusion first; numbered rows, percentages and plain addresses follow', () => {
    const html = render();
    assert.ok(html.indexOf(summary) < html.indexOf('<table'));
    assert.ok(html.indexOf('差异概括') < html.indexOf('各钱包指标'));
    assert.equal(html.split(summary).length-1, 1);
    assert.equal((html.match(/<th\b/g)||[]).length, 6);
    assert.ok(html.indexOf(addresses[0]) < html.indexOf(addresses[1]));
    for (const value of ['钱包1','钱包2','80%','90%','30%','20%','>300<','>200<','交易次数']) assert.ok(html.includes(value), value);
    assert.doesNotMatch(html, /已返回经过SQL核验|证据解读|PRIVATE_SCORE|PROFILE_SHOULD_NOT_RENDER|<a\b|href=/);
  });
  await t.test('uses SQL percentages, preserves precision and displays NULL explicitly', () => {
    const html = render({ data: { kind: 'diverse_wallets', items: [{ ...items[0], roi_percent: null,
      win_rate_percent: null, pnl_sol: '123456789012345678.123456789000' }] } });
    assert.ok(html.includes('123456789012345678.123456789'));
    assert.equal((html.match(/<td>—<\/td>/g)||[]).length, 2);
    assert.doesNotMatch(html, /NaN|undefined|80%|30%/);
  });
  await t.test('degraded answers keep metrics without invented conclusions; failures hide data', () => {
    const partial = render({ status: 'partial', code: 'MODEL_TIMEOUT', message: '仅展示核验数据', analysis: null });
    assert.ok(partial.includes('MODEL_TIMEOUT') && partial.includes('<table'));
    assert.doesNotMatch(partial, /差异概括|胜率最高/);
    for (const status of ['error','no_data']) {
      const html = render({ status, code: 'NO_DATA' });
      assert.doesNotMatch(html, /<table|差异概括|胜率最高/);
    }
  });
  await t.test('other scenarios retain their existing data-before-analysis layout', () => {
    const html = render({ scenario: 'performance', data: { kind: 'wallet_evaluation', items },
      analysis: { summary: '兼容评价证据解读' } });
    assert.ok(html.indexOf('wallet-card') < html.indexOf('兼容评价证据解读'));
    assert.doesNotMatch(html, /representative-table|差异概括/);
  });
});
