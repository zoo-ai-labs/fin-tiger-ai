# 历史v2运行说明

旧编号与旧gold专用，不与新版v3混合计分。当前入口见[新版运行说明](rag_baseline.md)。

# Q4～Q6：RAG基线、优化开关与配对评测

Q4查30D短线相似钱包并总结共同特征；Q5对Q4原候选按原30D已实现盈亏排序并点评第一名；Q6查180D长期稳健相似钱包并总结共同点。完整问句见设计文档第2章及[评测题集v2](../evaluation/rag_cases_v2.json)。旧v1保留历史编号，不与v2混合计分。

逐阶段实现、边界case、核心代码和单case执行指令见[设计文档8.5测试表](design.md#section-8-5)，总览见[8.1策略表](design.md#section-8-1)。

## 配置及切换

推荐使用后端环境变量开关，默认关闭：

```bash
# 基线：单路向量检索
AGENT_RAG_OPTIMIZATION_ENABLED=false .venv/bin/python -m smart_money_agent

# 优化：两组关键词查询 + 向量 + RRF + 风格规则重排及过滤
AGENT_RAG_OPTIMIZATION_ENABLED=true .venv/bin/python -m smart_money_agent
```

切换时先停止原服务，再用新配置启动；也可修改应用.env后重启。Compose透传相同开关。当前没有前端切换按钮或远程修改配置接口。

`AGENT_RAG_MODE=baseline|optimized` 保留兼容。当显式提供布尔开关时，布尔值优先，即使旧.env仍是RAG_MODE=baseline，开关true也会进入optimized；开关false始终进入baseline。没有布尔配置时才按RAG_MODE推导。

```dotenv
AGENT_RAG_OPTIMIZATION_ENABLED=false
AGENT_RAG_CANDIDATE_LIMIT=20
AGENT_RAG_MIN_STYLE_SIMILARITY=0.35
```

后两项只影响优化检索：每路候选预算5～100，相关性阈值0～1；不是已证实的最佳参数，应在冻结的小样本上校准。默认基线完全不执行这些阶段。
请求体、parameters或HTTP头不能改变服务模式。启动日志和响应 `meta.rag_mode` 表示实际模式。
切换后使用新会话和新request_id；相同请求ID仍按幂等契约返回历史响应，不重新执行。

## 方法表：适合PPT

|问题|阶段|实际实现的方法|具体实现|
|---|---|---|---|
|Q4：30D短线相似钱包与共同特征|检索前|受控查询扩展、模板化多查询|保留原钱包/30D；根据目标真实特征生成“持有时间”和“交易频率＋活跃度”两组词项；不生成虚构钱包向量|
|Q4|检索中|Hybrid Search＋RRF|精确余弦向量、两组BM25各取最多20个，合并去重并按RRF融合；最多60个联合候选|
|Q4|检索后|SQL风格重排＋相关性过滤|按日均频率、持有中位数、活跃日占比的对称相对差异计算风格匹配，结合融合分排序，过滤低匹配项，最多5个|
|Q5：Q4原候选盈利排序与第一名点评|上下文获取前|指代消解和来源绑定（两种模式共有）|始终绑定本会话Q4原候选、原批次、30D；模式切换后需重查Q4；不重新全库召回|
|Q5|生成前|定向证据选择|仍由SQL排序，模型只见第一名的认证命题；优化模式额外提供可用胜率命题，供与盈亏、ROI或样本说明择要组合|
|Q6：180D稳健相似钱包与共同点|检索前|受控查询扩展、模板化多查询|保留原钱包/180D；从真实数据生成“持有时间”和“回撤＋波动”两组词项|
|Q6|检索中|Hybrid Search＋RRF|同Q4，但限制steady风格和180D；向量/两组关键词在同一合法候选集合计算|
|Q6|检索后|SQL风格重排＋相关性过滤|按持有中位数、回撤/投入、日PnL标准差/投入的相对接近程度重排，过滤低匹配项；不将窗口长自动解释为安全|

这里的多查询是两组不同的受控关键词检索，不是同一目标向量重复查询，也不是让LLM生成若干同义句。HyDE、开放式LLM查询改写、动态问题分解、Cross-Encoder未接入本版。

## 两种实际调用链

```text
开关false：Q4/Q6 → 单次余弦TopK → SQL共同证据 → GLM rag_summary → 引用/文本校验 → 保存并返回
开关true ：Q4/Q6 → 目标真实特征派生词项 → 向量+两组BM25 → RRF → 风格重排/过滤
                    → SQL共同证据 → 同一个GLM生成契约 → 校验 → 保存并返回
Q5两模式：定位本模式Q4 → 原批次30D原候选 → SQL按PnL排序 → 第一名认证命题 → GLM点评 → 校验
```

`similar.sql` 是未优化基线，`similar_optimized.sql` 是优化实现；`similar_hybrid_legacy.sql` 仍只是历史参考。使用同一行为向量、快照和生成模型，不新增向量表、Embedding调用、数据库迁移或ETL重发批次。
扩展词由在线SQL根据已发布features生成，不修改wallet_vectors.document_terms，不读取外部自由文本，不调用在线Dune。必要的batch/window/feature_version、eligible、trusted、blocked和风格置信度过滤两模式始终生效。

优化策略版本为 `style-hybrid-v1`。受控标签包括持有时间小时/天/更长、日均频率是否至少1、活跃日占比是否至少0.5、回撤/投入是否不超过0.2、日PnL标准差/投入是否不超过0.1；候选与目标采用完全相同规则。标签不直接等同于投资安全结论。

三路RRF采用 `sum(1/(60+rank))`。风格接近度每维为 `1-abs(a-b)/max(abs(a),abs(b),0.000001)`，防止单位尺度直接混加：Q4按频率0.4、持有0.4、活跃0.2加权；Q6按持有0.4、回撤比0.35、归一化波动0.25加权。最终分为 `0.8*风格分+0.2*(RRF/(3/61))`，按最终分降序、余弦距离升序、地址排序打破并列。风格分不足阈值或关键证据缺失时不补造候选，允许少于5个或NO_DATA。

对外 `similarity` 始终是原余弦距离映射 `1-distance/2`；`final_score` 基线等于该相似度，优化版是最终重排分，二者不能当作同一量纲评价提升。Q5仍只按已实现盈亏排序，不按相关性得分。

## 证据、异常与模式隔离

两模式共用rag_context.sql和受约束生成：共同命题必须覆盖全部返回候选且至少两个钱包；证据不足明确说明。模型只选择一至两条授权短句，以分号连接、句号结束。Q5必须含第一名盈亏命题，可补ROI、样本或优化模式的胜率命题；不能推断盈利原因或未来收益。

Q5的非空来源结果必须与当前模式一致，不一致返回NEEDS_CLARIFICATION，请在当前模式重新执行Q4。来源本身无候选则沿用NO_DATA。不能把优化候选加进基线Q4结果，也不能为了盈利过滤掉原候选中的亏损钱包。
模型超时/JSON或证据失败：保留已核验data，partial、analysis=null。数据库/快照/来源失败不让模型补答。原前端已展示analysis.summary，不需要修改前端。

## 监控与可比较结果

响应meta增加可空 `rag_diagnostics`。优化检索有结果时提供policy_version、candidate_budget、query_count、vector_candidates、keyword_candidates（两路去重后数量）、fused_candidates、filtered_candidates、returned_count；空结果时该字段为空，不假造阶段计数。Q5保留source_request_id。

Langfuse出现真实 `retrieval.baseline` 或 `retrieval.optimized`，后者带SQL返回的阶段计数；共同使用rag.context_build、rag.generate、llm.rag_summary和rag.summary_validate。优化SQL中的CTE不伪造为独立耗时Span。根Trace也记录模式和诊断摘要。

## 两轮配对评测

“两轮”指基线配置一轮、优化配置一轮；不是同一配置设置 `--rounds 2`。固定同一代码版本、快照、问题、模型和预算。

1. 复制[基线配置模板](../evaluation/rag_baseline_config.example.json)为rag_baseline_config.local.json，替换真实模型ID。
2. 复制[优化配置模板](../evaluation/rag_optimized_config.example.json)为rag_optimized_config.local.json，保持模型和其余配置一致。不要在文件中填写密钥/DSN。
3. 服务关闭优化，执行第一条命令；记录报告group_run_id。
4. 服务开启优化并重启，以新会话执行第二条命令，用真实基线ID替换占位值。

```bash
# EVAL_API_KEY和EVAL_DATABASE_DSN已配置；两个目标钱包需有新鲜已发布的有效向量。
.venv/bin/python -m smart_money_agent.evaluation \
  --base-url http://127.0.0.1:8000 \
  --config evaluation/rag_baseline_config.local.json \
  --cases evaluation/rag_cases_v2.json --dataset-version rag-q456-v2 \
  --run-key rag-baseline-001 --rounds 1 > reports/rag-baseline-live.json

.venv/bin/python -m smart_money_agent.evaluation \
  --base-url http://127.0.0.1:8000 \
  --config evaluation/rag_optimized_config.local.json \
  --cases evaluation/rag_cases_v2.json --dataset-version rag-q456-v2 \
  --run-key rag-optimized-001 --rounds 1 \
  --compare-to-group-id BASELINE_GROUP_RUN_ID > reports/rag-optimized-live.json
```

评测验证响应实际模式、资格、SQL财务值、来源及排序、总结存在和证据归属。优化SQL还由独立小语料参考核验BM25、RRF、风格分及最终顺序；基线继续独立核验精确余弦TopK。

本地有PostgreSQL/pgvector时，可运行自动创建、停止并清理临时数据库的脚本：

```bash
.venv/bin/python scripts/test_rag_modes.py
```

脚本不用业务DSN，导出reports/rag-modes-evaluation.json和测试日志。使用真实PostgreSQL/pgvector、合成钱包事实及MockModel，不是两个正式钱包的线上GLM质量评测。
PPT可并排展示回答、特征匹配证据、阶段计数和耗时/Token；正式质量提升需人工相关性标签。契约通过率不等于检索质量提升，MockModel无真实Token/成本，不记为零成本。

## 1000条固定语料

默认ETL文件现为wallets-1000-v2，包含两个正式参照地址及独立的风格近邻/干扰族群。运行对照前只发布一次，保持同一batch、生成模型及策略参数；勿在两轮之间重新ETL或调参。生成方式、旧27条保留、小样例回归和独立gold说明见[1000条测试数据设计](wallet_test_data.md)。脚本会额外导出reports/wallets-1000-rag-evaluation.json，不把小样例契约报告冒充大数据质量报告。
