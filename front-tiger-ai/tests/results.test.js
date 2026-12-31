import test from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';
import react from '@vitejs/plugin-react';

test('result rendering preserves precision/nulls, degraded data, missing windows and plain wallet addresses', async (t) => {
  const vite = await createServer({
    configFile: false, define: { __QUESTION_LOCALE__: '"zh"' }, plugins: [react()],
    server: { host: '127.0.0.1', middlewareMode: true, hmr: false, watch: null },
    appType: 'custom',
  });
  t.after(() => vite.close());
  const { default: ChatResult } = await vite.ssrLoadModule('/src/components/ChatResult.jsx');
  const address = '11111111111111111111111111111111';
  const item = {
    wallet_address: address, explorer_url: `https://explorer.solana.com/address/${address}`,
    window_days: 30, available: false, pnl_sol: '123456789012345678.123456789', roi: null, win_rate: '0.123456789',
    missing_reasons: ['WINDOW_UNAVAILABLE'],
  };
  const render = (updates) => renderToStaticMarkup(React.createElement(ChatResult, { result: {
    status: 'partial', code: 'PARTIAL_DATA', message: '仅一窗口可用',
    data: { kind: 'wallet_period_comparison', items: [item] }, analysis: null,
    meta: { as_of: '2026-11-09T00:00:00Z' }, disclaimer: '内容不构成任何投资建议。', ...updates,
  } }));
  const html = render();
  for (const text of ['部分结果', '仅一窗口可用', '123456789012345678.123456789', '0.123456789', '—',
    '该时间窗暂无数据', '内容不构成任何投资建议。']) assert.ok(html.includes(text), text);
  assert.ok(!html.includes('证据解读'));
  assert.doesNotMatch(html, /数据时间|<time\b|2026-11-09T00:00:00Z/);
  assert.ok(html.includes(`<span>${address}</span>`));
  assert.doesNotMatch(html, /<a\b|href=|↗|explorer\.solana\.com/);
  const unsafe = render({ data: { kind: 'wallet_links', items: [{ ...item, explorer_url: 'javascript:alert(1)' }] } });
  assert.ok(unsafe.includes(`<span>${address}</span>`));
  assert.doesNotMatch(unsafe, /<a\b|href=|javascript:/);
  for (const status of ['no_data', 'unknown', 'needs_clarification', 'error']) {
    assert.ok(!render({ status }).includes('123456789012345678.123456789'));
  }
  const similar = render({ status: 'ok', scenario: 'similar_short', data: { kind: 'similar_wallets', items: [{
    ...item, similarity: '-0.75', cosine_distance: '1.75', final_score: 'HIDDEN_COMPOSITE',
    common_features: [{ name: 'HIDDEN_BEHAVIOR', value: '42' }],
  }] } });
  for (const value of [address, '余弦相似度', '-0.75', '余弦距离', '1.75']) assert.ok(similar.includes(value), value);
  assert.doesNotMatch(similar, /综合得分|行为特征|HIDDEN_COMPOSITE|HIDDEN_BEHAVIOR/);
  const analysis = render({ analysis: {
    summary: '经核验摘要', summary_points: [{ text: '表现' }, { text: '活跃度' }, { text: '注意事项' }],
    strengths: [{ text: '优势证据' }], risks: [{ text: '风险证据' }], limitations: ['样本局限'],
  } });
  for (const text of ['经核验摘要', '表现', '活跃度', '注意事项', '优势证据', '风险证据', '样本局限']) assert.ok(analysis.includes(text), text);
});
