import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';
import { existsSync } from 'node:fs';

for (const locale of ['en', 'zh']) {
  test(`home, standard questions, chat requests and ranking labels in ${locale}`, async (t) => {
    const previous = process.env.AGENT_QUESTION_LOCALE;
    process.env.AGENT_QUESTION_LOCALE = locale;
    t.after(() => {
      if (previous === undefined) delete process.env.AGENT_QUESTION_LOCALE;
      else process.env.AGENT_QUESTION_LOCALE = previous;
    });
    const vite = await createServer({
      server: { host: '127.0.0.1', middlewareMode: true, hmr: false, watch: null, ws: false },
      appType: 'custom', optimizeDeps: { noDiscovery: true, include: [] },
    });
    t.after(() => vite.close());
    const { default: App } = await vite.ssrLoadModule('/src/App.jsx');
    const { default: ChatResult } = await vite.ssrLoadModule('/src/components/ChatResult.jsx');
    const ui = await vite.ssrLoadModule('/src/locale.js');
    const { createRequest, sendMessage } = await vite.ssrLoadModule('/src/api/chat.js');
    assert.equal(ui.locale, locale);
    const html = renderToStaticMarkup(React.createElement(App));
    assert.equal((html.match(/class="chip"/g) || []).length, 3);
    const shared = existsSync('../backend-tiger-ai/smart_money_agent/src/smart_money_agent/fixtures/questions.json');
    assert.equal(ui.suggestions.length, shared ? 13 : 3);
    assert.equal(html.includes('<details'), shared);
    for (const text of ui.suggestions) {
      assert.ok(html.replaceAll('&#x27;', "'").includes(text));
      assert.equal(/\p{Script=Han}/u.test(text), locale === 'zh');
      const request = createRequest(text, 'test');
      await sendMessage(request, { fetchImpl: async (_, options) => {
        assert.equal(options.headers['Accept-Language'], locale);
        assert.equal(JSON.parse(options.body).message, text);
        return Response.json({ status: 'ok', code: 'OK', message: '' });
      } });
    }
    if (locale === 'en') {
      assert.doesNotMatch(html, /\p{Script=Han}/u);
      assert.match(ui.suggestions[0], /top 8 Solana wallets by realized PnL over the last 30 days/);
      assert.match(ui.suggestions[1], /top 8 Solana wallets by realized PnL over the last 180 days/);
      assert.match(ui.suggestions[2], /top 3 Solana wallets by win rate over the last 30 days/);
    } else {
      assert.match(html, /最近30天Solana胜率TOP3的钱包地址/);
    }
    const result = { status: 'ok', code: 'OK', scenario: 'top_win_rate', meta: { window_days: 30 },
      disclaimer: '内容不构成任何投资建议。', data: { kind: 'wallet_rank',
        items: [{rank: 1, wallet_address: 'example', win_rate_percent: '77.1200'}] } };
    const ranking = renderToStaticMarkup(React.createElement(ChatResult, { result }));
    assert.match(ranking, /77\.12%/);
    assert.ok(ranking.includes(locale === 'en' ? 'Wallet address' : '钱包地址'));
    if (locale === 'en') assert.doesNotMatch(ranking, /\p{Script=Han}/u);
  });
}

test('standalone defaults to English and leaves free text unchanged', async () => {
  const { locale, suggestions } = await import('../src/locale.js');
  const { createRequest } = await import('../src/api/chat.js');
  assert.equal(locale, 'en');
  assert.equal(suggestions.length, 3);
  assert.doesNotMatch(suggestions.join(''), /\p{Script=Han}/u);
  assert.equal(createRequest('My own question', 'test').message, 'My own question');
});
