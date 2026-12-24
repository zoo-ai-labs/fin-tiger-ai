# smart-money 基础监控使用指南

实现范围及字段定义见[设计第12章](design.md#section-12)。
本次包含调用链、延迟、Token、基础错误及RAG双模式实验对比；自动异常回归Dataset和通知流水线为后续范围。
完整操作、字段与边界见[设计12.6](design.md#langfuse-rag-comparison)。

原问题重复测试、跨轮统计与自动看板见[操作指南](repeat_monitoring.md)及[设计12.7](design.md#repeat-monitoring)。专用入口为`python -m smart_money_agent.repeat_cli`，默认两种模式交替执行、每模式10次，须指定当前新鲜试卷版本。

## 启动及真实验证

应用私有 `.env` 中保持 `AGENT_LANGFUSE_ENABLED=true`，以及已有 public/secret key、host。
支持标准 LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY / LANGFUSE_BASE_URL，AGENT_* 优先。
改代码后需重启服务或重跑 pytest。真实测试的快照前置校验位于 API 外，若先失败，不会产生业务请求 Trace；
要检查失败请求 Trace，可用下方 --chat 从真实 API 发起查询。

从仓库根目录执行：

```bash
.venv/bin/python deploy/check_langfuse.py
.venv/bin/python deploy/check_langfuse.py --chat --metrics
.venv/bin/python deploy/langfuse_metrics.py --hours 24
# 只输出查询定义，不联网、不打印凭据：
.venv/bin/python deploy/langfuse_metrics.py --print-queries
```

--chat 会调用真实模型与配置中的 PostgreSQL 并保存请求。Jev 需要代理时按应用 README
在同一终端 export HTTPS_PROXY、NO_PROXY，并设置 AGENT_ROUTER_TRUST_ENV=true、AGENT_ROUTER_TIMEOUT=10。
DATA_STALE 说明业务快照不满足有效期；只验证失败监控成功，不绕过门禁。

## 在控制台看到更多内容

1. 在对应项目选择正确 environment（本机 dev）和发布后的时间范围。
2. Observations 中找 `smart_money.request`；Tree 看父子关系，Timeline 看耗时。
3. `AGENT_LANGFUSE_CAPTURE_CONTENT=false`时根Input/Output是摘要；true时Input含问题原文、Output是最终Chatbot完整业务JSON，模型Generation含协议请求和响应。
4. `langchain.*` 对应实际 LangChain Runnable；`tool.*` 是授权工具，`retrieval.baseline` 是单路向量检索，`retrieval.optimized` 是优化检索。
5. 选择 `llm.route/plan/interpret/rag_summary` 的 generation 看实际模型、HTTP状态、Token 与耗时。
6. Sessions 使用正式 session.id 串联多轮请求；用户字段为去标识 principal。
7. ERROR 按 statusMessage 和 metadata.code/error_category 查根因；WARNING 包含部分降级。

Graph 根据 agent/chain/tool/retriever 等 observation 显示执行结构；没有执行的阶段不会出现。
普通日志继续只保留摘要。内容上报需显式开启；本机私有.env已开启，重启服务后生效。超过配置上限会标记content_truncated。

## 在Langfuse比较RAG优化前后

后端配置：

```ini
AGENT_LANGFUSE_ENABLED=true
AGENT_LANGFUSE_CAPTURE_CONTENT=true
AGENT_LANGFUSE_EXPERIMENTS_ENABLED=true
AGENT_LANGFUSE_COMPARISON_GROUP=rag-demo
```

**手工前端测试**：用`AGENT_RAG_OPTIMIZATION_ENABLED=false`启动后端、新建对话并输入问题；正常退出后用true重新启动，保持comparison_group、数据、模型和问题相同，再新建对话输入。
前端无需改动。根Trace记录实际完整问答及耗时；后台异步关联`smart-money/manual-<group>-<batch_id>`数据集。
到Datasets/Experiments选中同题的baseline和optimized两条run进入Compare；每次交互为独立run，名称含模式和request_id，避免重复题覆盖。
手工模式没有gold，不制造正确性或自动一致性评分；两版答案可并排查看。无快照失败请求在no-snapshot中，与有效批次分开。

**自动六题对比和评分**：使用11.12已冻结、建卷且未过期的版本，把下方占位版本替换为实际版本：

```bash
AGENT_MODEL_MODE=live AGENT_ROUTER_TRUST_ENV=true AGENT_ROUTER_TIMEOUT=10 \
.venv/bin/python -m smart_money_agent.eval_suite_cli \
  --dataset-version YOUR_FRESH_DATASET_VERSION --mode both \
  --questions Q4,Q5,Q6,Q8,Q9,Q10
```

该命令读取本地.env的Langfuse开关；输出实验组run-key和Langfuse投递状态。
在`smart-money/<版本>-<hash>`数据集的Experiments选`<run-key>:baseline:1`和`<run-key>:optimized:1`进入Compare。
完整答案、延迟、Token/成本来自原API Trace；`structured_correct`与gold比较，`baseline_consistency`比较两版业务字段并列出差异路径；两者含义不同。
`--questions Q8`只测一题；`--rounds 5`分别跑5轮。已有expired版本不能绕过新鲜度检查，本次代码更新后需创建新计划。

如果云端关联失败，本地评测仍保留。补传不会重新调用模型：

```bash
.venv/bin/python -m smart_money_agent.langfuse_comparison --run-key YOUR_RUN_KEY --recover-traces
```

v4修复后，只有在云端experiment-items回读成功才返回verified；旧submitted结果可能只写入旧兼容接口，并不会出现在v4页面。
只测试Q1等非RAG题时实验发布为not_applicable。
缺失usage是未知，known_*仅为已知小计；两个失败答案不会获得一致性分数，未执行题不会造Trace。
普通页面逐次提问的实验关联是有界后台任务，失败会记安全告警；批量评测的已执行结果支持上面的命令补传。

### 2026-11-24：已恢复的Q6两轮

项目`My Project`，数据集`smart-money/smart-money-thirteen-q-v3-4d2196fb0e43238e`。
进入Experiments后选择`q6-baseline-20261124-01:baseline:1`和`q6-optimized-20261124-01:optimized:1`，Compare查看。
两条实验已通过云端回读，各1个Q6题项，原Trace的41个节点、耗时、答案及Token保留，无模型重跑。
原补传实现使用旧dataset-run-items接口；现已改为v4 OTEL属性及精确恢复，新评测直接传播实验属性。
恢复记录见`reports/langfuse-q6-baseline-v4-restoration.json`和`reports/langfuse-q6-optimized-v4-restoration.json`。

## 三类看板

在 Dashboards 建立 Widgets，均限定环境和时间范围：

| 看板 | 数据源及筛选 | 指标与分组 |
|---|---|---|
| 请求/异常 | Observations，name=smart_money.request | count、平均/P95 latency；失败请求查看ERROR根记录 |
| 请求/异常 | Scores(boolean)，observationName=smart_money.request，name=request_failed 或 request_degraded | avg(value)为比例；count为分母，成功也有0值 |
| 性能 | Observations，traceName=smart_money.request | 按name分组avg/P95 latency，进入最慢Trace的Timeline |
| 用量/成本 | Observations，traceName=smart_money.request、type=GENERATION | 按providedModelName及name分组，sum(inputTokens/outputTokens/totalTokens/totalCost) |

Metrics API 的 latency 为毫秒，Observations API 的 latency 为秒；脚本已按接口分别命名。
Score 绑定本次根 observation，使用 Scores API v3 回读；旧 Scores 读取接口可能返回410。
刚 flush 后 Score 可能晚于 Trace 可见，暂时为空时需稍后重查，不能把空数据解释为错误率0。
根 Token 小计不是重复收费来源；看板只汇总 generation。不要将 input+output+total 相加。
缺失供应商用量不等于0；usage_complete=false表示存在未知用量。无价格的空值/0聚合不代表免费。
Project Settings → Models 中按实际模型名称匹配价格；不要给 Jev 杜撰价格。
Prices 按新请求生效，历史数据不自动重算。

## 基础告警建议

本次未配置账户通知渠道。需要通知时，在 Alerts 创建规则并选择已有通知 automation：

- Scores(boolean)，request_failed 的 avg > 0.05，选择适合业务流量的窗口。
- Scores(boolean)，request_degraded 的均值持续升高。
- Observations，name=smart_money.request 的 P95 latency > 20000ms（以控制台显示单位为准）。
- 对 response.persist / response.persist_error 的 ERROR 数量设规则，及时发现保存失败。

这些是初始目标，需用真实流量调优。低流量不直接套用5%阈值；最小样本量、连续窗口等组合条件
若不可在控制台表达，则用外部指标告警。错误率按根请求算，不按所有ERROR子span算。
模型超时/429后重试成功的请求仍属于成功；partial进入降级率；合法无数据/未知意图不自动算系统失败。

## 异常样本与边界

先在 Observations 筛选失败 trace，审核、脱敏后手动形成用例：输入、预期意图/工具、预期错误或输出约束、
模型/代码/数据批次版本。确认预期结果后加入 Dataset 或项目回归测试；失败输出不直接作为标准答案。
不自动把安全攻击原文转为可信 few-shot。自动收集、去重、标注与定期评测未包含在基础版。

ASGI耗时包括服务端发送完成，不代表浏览器端响应时间；检索SQL内部各CTE不分别计时；
普通逻辑错误须校验规则/评测识别。Langfuse SDK故障可丢失遥测，基本存活/ETL/出口监控仍应使用独立探针。

参考：[Langfuse Metrics](https://langfuse.com/docs/metrics/features/metrics-api)、
[Alerts](https://langfuse.com/docs/observability/features/alerts)、
[Token与成本](https://langfuse.com/docs/observability/features/token-and-cost-tracking)。

Q4～Q6新增rag.context_build、rag.context、rag.generate及rag.summary_validate。根Trace和响应meta含rag_mode，Q5含source_request_id，便于确认来源Q4而非Q6。

优化检索Trace的策略为two_keyword_queries_vector_rrf_style，metadata.diagnostics来自实际SQL，包含两路查询数、向量/关键词候选、融合/过滤/最终数量。
根输出包含rag_mode及rag_diagnostics，可按模式比较全链路、检索SQL、rag_summary耗时和Token。SQL内CTE不拆成虚构的子阶段计时；指标好坏必须结合人工相关性评审，不能把调用成功率当作检索准确率。
