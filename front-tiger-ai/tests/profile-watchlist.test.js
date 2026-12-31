import test from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';
import react from '@vitejs/plugin-react';

test('Q8 and Q9 use only four performance metrics', async t => {
  const vite=await createServer({configFile: false, define: { __QUESTION_LOCALE__: '"zh"' },plugins:[react()],server:{host:'127.0.0.1',middlewareMode:true,hmr:false,watch:null},appType:'custom'});
  t.after(()=>vite.close());
  const {default:ChatResult}=await vite.ssrLoadModule('/src/components/ChatResult.jsx');
  const item={rank:1,wallet_address:'example-wallet',pnl_sol:'42.00',roi:'0.4',win_rate:'0.8',trade_count:12,
    closed_trades:99,token_count:88,data_coverage:'0.99',features:[{name:'median_holding',value:'123'}]};
  const render=result=>renderToStaticMarkup(React.createElement(ChatResult,{result:{status:'ok',code:'OK',message:'已返回结果',meta:{answer_policy:'profile-four-metrics-three-sentences-v1'},...result}}));
  await t.test('profile shows one three-sentence summary without duplicate sections or extra metrics',()=>{
    const summary='最近180天已实现盈亏42 SOL，ROI为40%。胜率80%，交易12次。这四项指标仅反映历史表现。';
    const html=render({scenario:'wallet_profile',data:{kind:'wallet_profile',items:[item]},analysis:{summary,summary_points:[{text:summary}],strengths:[{text:'重复解释'}]}});
    assert.ok(html.includes(summary));
    assert.equal(html.split(summary).length-1,1);
    assert.doesNotMatch(html,/已平仓交易|代币数|数据覆盖率|median_holding|重复解释|证据解读|wallet-card/);
  });
  await t.test('watchlist table shows exactly rank/address/four metrics even if extra fields arrive',()=>{
    const html=render({scenario:'filtered_watchlist',data:{kind:'wallet_watchlist',items:[item]},analysis:null});
    assert.equal((html.match(/scope="col"/g)||[]).length,6);
    for(const name of ['排名','钱包地址','PnL（SOL）','ROI','胜率','交易次数','example-wallet']) assert.ok(html.includes(name));
    assert.doesNotMatch(html,/已平仓交易|代币数|数据覆盖率|median_holding|wallet-card|<a\b/);
  });
  await t.test('profile model failures retain raw four-metric data and explicit partial status',()=>{
    const core={...item,roi:null,win_rate:null,trade_count:0};
    const html=render({status:'partial',code:'MODEL_TIMEOUT',message:'解释暂不可用',scenario:'wallet_profile',data:{kind:'wallet_profile',items:[core]},analysis:null});
    assert.ok(html.includes('MODEL_TIMEOUT')&&html.includes('example-wallet'));
    assert.doesNotMatch(html,/钱包交易表现概括|undefined|已平仓交易|代币数|数据覆盖率/);
  });
  await t.test('legacy Q8 formats and unversioned summaries never show auxiliary metrics or prose',()=>{
    for (const kind of ['wallet_evaluation','wallet_profile']) {
      for (const status of ['ok','partial']) {
        const html=render({status,scenario:'wallet_profile',meta:{},
          message:'OLD_MESSAGE_COVERAGE',data:{kind,items:[{...item,
            similarity:'0.9',cosine_distance:'0.1',reasons:['OLD_REASON_TOKEN'],
            risk_codes:['OLD_RISK_SAMPLE'],missing_reasons:['OLD_MISSING_COVERAGE']}]},
          analysis:{summary:'OLD_SUMMARY_HOLDING',summary_points:[{text:'OLD_POINT_SAMPLE'}],
            strengths:[{text:'OLD_STRENGTH_TOKEN'}],risks:[{text:'OLD_RISK_SAMPLE'}],limitations:['OLD_LIMIT_COVERAGE']}});
        for(const name of ['PnL（SOL）','ROI','胜率','交易次数','example-wallet']) assert.ok(html.includes(name));
        assert.equal((html.match(/<dt>/g)||[]).length,4);
        assert.ok(html.includes('请重新提问'));
        assert.doesNotMatch(html,/OLD_|已平仓交易|代币数|数据覆盖率|median_holding|余弦|证据解读/);
      }
    }
  });
  await t.test('all watchlist payload versions ignore extra metrics, explanations and backend display messages',()=>{
    for(const scenario of ['filtered_watchlist','diverse_watchlist','watchlist']) {
      for(const kind of ['wallet_watchlist','wallet_rank']) {
        for(const status of ['ok','partial']) {
          const html=render({status,scenario,message:'OLD_MESSAGE_COVERAGE',data:{kind,items:[item]},
            analysis:{summary:'OLD_SUMMARY_HOLDING',summary_points:[{text:'OLD_POINT_SAMPLE'}],
              risks:[{text:'OLD_RISK_SAMPLE'}],limitations:['OLD_LIMIT_COVERAGE']}});
          assert.equal((html.match(/scope="col"/g)||[]).length,6);
          assert.ok(html.includes('example-wallet'));
          assert.doesNotMatch(html,/OLD_|已平仓交易|代币数|数据覆盖率|median_holding|证据解读|wallet-card/);
        }
      }
    }
  });
  await t.test('missing metric values remain explicit and failed queries do not render a success table',()=>{
    const html=render({status:'partial',scenario:'wallet_profile',data:{kind:'wallet_evaluation',items:[{wallet_address:'example-wallet'}]},analysis:null});
    assert.equal((html.match(/<dt>/g)||[]).length,4);
    assert.equal((html.match(/<dd>—<\/dd>/g)||[]).length,4);
    const noData=render({status:'no_data',scenario:'diverse_watchlist',code:'NO_DATA',message:'没有符合条件的钱包',data:{kind:'wallet_rank',items:[]}});
    assert.ok(noData.includes('没有符合条件的钱包'));
    assert.doesNotMatch(noData,/<table/);
  });
});
