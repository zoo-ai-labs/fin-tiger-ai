import test from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';
import react from '@vitejs/plugin-react';

test('metric definitions show names and meanings without wallet UI', async (t) => {
  const vite = await createServer({ configFile: false, define: { __QUESTION_LOCALE__: '"zh"' }, plugins: [react()],
    server: { host: '127.0.0.1', middlewareMode: true, hmr: false, watch: null }, appType: 'custom' });
  t.after(() => vite.close());
  const { default: ChatResult } = await vite.ssrLoadModule('/src/components/ChatResult.jsx');
  const items = [{code:'pnl',name:'PnL（已实现盈亏）',meaning:'盈利或亏损，不含未平仓浮动盈亏。'},
    {code:'win_rate',name:'胜率',meaning:'盈利平仓数除以盈利和亏损平仓数。'},
    {code:'roi',name:'ROI（投资回报率）',meaning:'已实现盈亏除以窗口有效买入本金。'},
    {code:'trade_count',name:'交易次数',meaning:'有效买卖事件数，不是交易币种数。'}];
  const base={status:'ok',code:'OK',scenario:'metric_definitions',intent:'metric_explain',
    message:'以下是本系统交易指标的含义。',data:{kind:'metric_definitions',items},analysis:null,meta:{}};
  const render=(changes={})=>renderToStaticMarkup(React.createElement(ChatResult,{result:{...base,...changes}}));
  await t.test('four definitions appear in a two-column table',()=>{
    const html=render();
    assert.equal((html.match(/scope="col"/g)||[]).length,2);
    assert.equal((html.match(/scope="row"/g)||[]).length,4);
    for(const value of ['指标名称','含义',...items.flatMap(i=>[i.name,i.meaning])]) assert.ok(html.includes(value),value);
    assert.doesNotMatch(html,/wallet-card|undefined|钱包地址|查询完成|时间窗|数据时间|已返回经过SQL核验|<a\b/);
  });
  await t.test('single-item results and failures are displayed honestly',()=>{
    const single=render({data:{kind:'metric_definitions',items:[items[2]]}});
    assert.equal((single.match(/scope="row"/g)||[]).length,1);
    const error=render({status:'error',code:'MODEL_TIMEOUT',message:'模型服务暂时不可用。'});
    assert.ok(error.includes('MODEL_TIMEOUT'));
    assert.doesNotMatch(error,/<table/);
  });
});
