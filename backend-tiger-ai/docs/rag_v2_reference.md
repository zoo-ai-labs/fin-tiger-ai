# 历史RAG v2设计与测试参考

本文件归档2026-11-13的旧编号：Q4短线相似、Q5原候选盈利排序、Q6稳健相似。**不代表当前Q4/Q5/Q6需求**。当前设计见[设计文档第8章](design.md#section-8)。旧评测题集v1/v2、gold与历史测试保留用于回归，不与v3混合计分。下文部分相对代码链接仍按原design.md位置解析。

<a id="section-8"></a>

## 8. RAG：离线特征、混合召回与证据验证

<a id="section-8-1"></a>

### 8.1 总体思路与优化策略总览

三个问题统一按“检索前 → 检索中 → 检索后”划分职责，但Q5是对已检索集合的后续追问：其检索前是定位Q4来源，检索中是原候选SQL取证/排序，检索后是第一名证据与点评，**不重新全库召回，也不套用Q4/Q6的关键词或相关性排序**。

开关 `AGENT_RAG_OPTIMIZATION_ENABLED=false`（默认）运行单路精确余弦基线；true运行受控词项扩展、向量＋两组BM25、RRF融合、风格重排及过滤。配置在启动时固定，切换需重启。兼容 `AGENT_RAG_MODE=baseline|optimized`，显式布尔开关优先。两模式使用同批次、同向量版本和同一个受约束生成契约；权限、风险、可信度等必要过滤始终生效。

|问题|阶段|优化策略|具体实现概览|基线对照|
|---|---|---|---|---|
|Q4：30D短线相似与共同特征|检索前|受控词项扩展、模板化多查询|保留目标地址/30D/最多5个；读目标真实features，产生“持有时间”和“频率＋活跃度”两组关键词|地址/窗口校验共有；基线不生成关键词查询|
|Q4|检索中|Hybrid Search、RRF|同一合格集合内向量＋两组BM25各取预算内候选，按地址去重融合|基线仅按余弦距离与地址取TopK|
|Q4|检索后|风格重排、相关性过滤、组内证据总结|按频率/持有/活跃度接近程度重排过滤，再对实际返回集合计算共同命题，LLM生成一句话|组内事实和生成守卫共有；基线无风格重排或相关性阈值|
|Q5：Q4原候选盈利排序与第一名点评|检索前|指代消解、来源绑定（共有）|同用户/会话最近五轮中定位Q4实际结果，固定来源请求、批次、30D和候选；非空来源要求同模式|两模式均禁止模型/用户重建或扩大候选|
|Q5|检索中|限定集合取证、SQL业务排序（共有）|只查原候选；按已实现盈亏降序、地址打破并列，不重新相似召回、不删亏损者|相关性优化不能改变Q5的盈利排序含义|
|Q5|检索后|定向证据选择、受约束点评|只对SQL第一名构造盈亏/ROI/样本命题；优化额外提供可用胜率命题，LLM择要点评|基线保留原盈亏/ROI/样本命题；两模式共用引用/文本校验|
|Q6：180D稳健相似与共同点|检索前|受控词项扩展、模板化多查询|保留目标地址/180D/最多5个；产生“持有时间”和“回撤＋归一化波动”两组关键词|基线不生成关键词查询，180天不自动等于多日持仓|
|Q6|检索中|Hybrid Search、RRF|同Q4，但使用180D和steady合格集合；关键词只来自同批次真实特征|不混用30D向量、文档或缩放参数|
|Q6|检索后|稳健风格重排、相关性过滤、证据总结|按持有/回撤比/日PnL标准差与投入之比重排，复核实际候选共有证据，再生成一句话|不将标签、统计窗口或低单项风险指标当成投资安全保证|

以下“阶段”是逻辑职责，不是额外的Agent或必定独立的SQL调用。Q4/Q6优化由一个参数化SQL的CTE执行；风格分可以在候选CTE预计算，但只在RRF后用于重排和过滤。Langfuse只记录真实整体SQL耗时及SQL返回的阶段计数，不为每个CTE伪造Span。

```text
Q4/Q6 false：固定查询范围 → 单路余弦TopK → 共同证据 → LLM → 校验/保存
Q4/Q6 true ：固定查询范围 → 目标词项扩展 → 向量＋两组BM25 → RRF → 风格重排/过滤
                              → 实际TopK共同证据 → 同一LLM契约 → 校验/保存
Q5两模式   ：来源定位/授权 → 原候选原窗口取证 → SQL按PnL排序 → 第一名证据 → 点评/校验/保存
```

没有实现HyDE、开放式LLM查询改写、动态问题分解或Cross-Encoder。这里的“多查询”明确指两组不同的关键词检索，不是同一目标向量重复查询。原历史similar_hybrid_legacy.sql不在执行工具注册表。

<a id="section-8-2"></a>

### 8.2 检索前：离线特征、范围固定与查询构造

#### 8.2.1 共有输入与离线向量边界

Jev只识别意图/场景及受限参数；Router核验明确地址、30D/180D窗口和最多5个结果。Q4固定30D、Q6固定180D，文本与parameters冲突时NEEDS_CLARIFICATION，不能让模型替换地址或暗换窗口。Repository先校验已发布、新鲜、未撤销批次，再确认同批次/窗口/版本的可信目标向量；不存在则VECTOR_NOT_FOUND，不在线补算。

行为向量为离线16维确定性特征，不是文本Embedding：日均交易频率、活跃日占比、持有时间中位数/P90、买入金额中位数/P90、去重代币数、头部代币投入占比、胜率（盈利平仓/(盈利＋亏损平仓)，不含盈亏平衡）、ROI、日PnL标准差、已实现回撤/投入、卖买比、交易间隔变异系数、小时分布熵、同槽交易占比。原始特征与缺失原因在wallet_metrics.features；ETL对两个窗口分别做有符号log、1%/99%缩尾、z-score、L2归一化，保存批次缩放工件。缺关键特征或零向量不入向量表，但不删除可用指标。

两模式复用InputGuard、严格Schema、ToolGate、参数化SQL及固定表/字段。优化词项只在SQL从受控标签和真实features生成，不拼接用户原文、外部文档指令或URL，不读取gold/manifest族群元数据，不调用在线Embedding或Dune。

#### 8.2.2 Q4：短线查询构造的具体case

|case|实际输入/条件|具体实现与结果|对应阶段测试|
|---|---|---|---|
|持有时长分桶|holding中位数以秒计|≤3600 → holding_hour；3600～86400之间且不含3600 → holding_day；>86400 → holding_long。由目标真实值决定，不因用户说“短线”就伪造短持仓|Q4_PRE_01、02、03|
|频率和活跃度边界|daily_frequency、active_day_ratio|频率≥1 → frequency_daily，否则frequency_occasional；活跃比例≥0.5 → active_majority，否则active_minority。1和0.5归入高档，29/30和14/30归入低档|Q4_PRE_01、02|
|两组查询|目标持有/频率/活跃标签|holding查询为[short_term, holding_term]；activity_or_risk查询为[short_term, frequency_term, active_term]，NULL词用array_remove移除|Q4_PRE_01～04|
|缺持有特征|真实holding=NULL|不生成holding_hour等虚构词；第一组只保留short_term。若目标关键风格证据不足，后续风格分NULL，最终不交付伪相似候选|Q4_PRE_04（故障夹具）|
|窗口冲突|问句30D，parameters.window_days=180|Router在查询快照前拒绝NEEDS_CLARIFICATION|Q4_PRE_05|

#### 8.2.3 Q6：长期稳健查询构造的具体case

|case|实际输入/条件|具体实现与结果|对应阶段测试|
|---|---|---|---|
|持有时长|使用实际中位数，不能从180D推断持仓长度|86400秒属于holding_day；86401属于holding_long|Q6_PRE_01、02|
|回撤分桶|drawdown_to_capital|≤0.20 → drawdown_bounded；>0.20 → drawdown_elevated|Q6_PRE_01、02|
|波动分桶|daily_pnl_stddev / NULLIF(invested_capital_sol,0)|≤0.10 → volatility_bounded；>0.10 → volatility_elevated；本金不可用时不伪造比值|Q6_PRE_01、02|
|两组查询|真实持有及风险词项|holding为[steady, holding_term]；activity_or_risk为[steady, drawdown_term, volatility_term]；移除NULL|Q6_PRE_01～03|
|缺特征/窗口冲突|holding=NULL或明确参数30D|缺特征不造词，无法计算有效风格分则不交付；180D问句与30D参数冲突在快照前请求澄清|Q6_PRE_03、04|

#### 8.2.4 Q5：来源固定的具体case

- 明确“Q4/短线”时，只从同主体、同会话最近五轮已完成摘要中选择最近similar_short；不能用Q6的steady结果代替。没有Q4则NEEDS_CLARIFICATION。
- Sessions.source从已持久化最终响应取实际候选地址和来源批次/窗口，再校验主体、会话、场景、来源状态、数量≤5、地址唯一合法及meta一致性。参数不能传入自建候选集合。
- 非空来源的rag_mode必须等于当前服务模式；切换后未重查Q4则NEEDS_CLARIFICATION。空来源继续NO_DATA，不把正常无数据误判为模式切换。
- 来源批次必须仍新鲜、已发布、未撤销；不因active_snapshot更新就改用新批次。明确30D与来源不一致时请求澄清。

这些是两模式共有的上下文可靠性保护，不计作优化新增召回能力；具体测试命令见8.5.2。

<a id="section-8-3"></a>

### 8.3 检索中：合法候选、混合召回、融合与盈利排序

#### 8.3.1 Q4/Q6的共同候选范围

baseline注册similar.sql，optimized注册similar_optimized.sql，均由Repository.query("similar_wallets", scope)执行。候选要求同batch/window/feature_version、eligible=true、is_blocked=false、向量trusted，排除目标地址；Q4 short_term_confidence≥0.8，Q6 steady_confidence≥0.8。先确定合法集合，再在该集合计算向量距离与关键词统计，不能先全库召回再放宽权限。

基线只按精确余弦距离升序、地址排序取K（最多5），不执行query_variants/BM25/RRF或相关性阈值。相似度定义仍是1-distance/2，范围0～1，不代表盈利概率。

#### 8.3.2 优化召回与融合的具体case

|case|具体实现|应观察/验证|
|---|---|---|
|单路向量|vector_ranked计算同范围余弦距离排名，vector_top截断每路预算|基线与优化向量均使用同一目标，不生成其他假向量|
|两组关键词|对8.2产生的两组词项分别计算BM25；N、df、avgdl仅来自合法候选，k1=1.2、b=0.75；documents将受控词项去重|keyword_ranked按query_id分组排序，不将两组查询当成同一排名|
|每路截断|AGENT_RAG_CANDIDATE_LIMIT默认20，合法5～100；向量和两组关键词各自取预算内结果|最多三倍预算的联合地址；不是先取Top5再假装扩大召回|
|RRF去重|每条命中贡献1/(60+rank)，三路UNION ALL后按wallet_address求和|同钱包跨路命中只返回一次，但累计其排名贡献；缺一路贡献0|
|关键词无命中|keyword_top空，但vector_top仍存在|RRF保留向量命中，不因BM25为空直接丢掉全部召回。最终是否返回还受后续风格阈值约束|
|并列与稳定性|向量同距/BM25同分时都按钱包地址打破并列|重复请求排名/分数稳定；不依赖SQL偶然返回顺序|

RRF的独立参考检查位于tests/test_rag_modes.py，分别覆盖30D/180D的关键词、融合和最终分。新增Q4_MID_01/Q6_MID_01专门覆盖关键词无命中，测试用阈值0隔离召回兜底，**不表示生产应关闭相关性过滤**。

#### 8.3.3 Q5的限定集合取证与排序case

rerank.sql使用服务端candidate_ids、target_wallet、原batch和window重新读取证据；只返回原候选。排序为realized_pnl_sol DESC、wallet_address ASC，与ROI、胜率、检索相关性分无关。亏损候选保留；只有2个来源就只排2个；同额收益用地址固定顺序。

Repository要求返回地址集合与原candidate_ids完全一致，否则DATA_NOT_READY，不扩大集合或悄悄丢失成员。Q5_MID_01通过[50,50,-10]检验并列和亏损保留；原有可靠性测试覆盖原快照、少于5个及跨主体来源。

<a id="section-8-4"></a>

### 8.4 检索后：风格重排、过滤、上下文与生成守卫

#### 8.4.1 Q4/Q6风格评分与过滤的具体case

优化策略版本style-hybrid-v1。对每个选定原始维度使用对称相对接近度：

```text
match(a,b) = 1 - abs(a-b) / max(abs(a),abs(b),0.000001)
Q4 style = 0.4*频率match + 0.4*持有match + 0.2*活跃比例match
Q6 style = 0.4*持有match + 0.35*回撤比match + 0.25*归一化波动match
final = 0.8*style + 0.2*(RRF/(3/61))
```

归一化波动是日PnL标准差/窗口投入，不将SOL金额与比例直接加权。该规则是当前工程策略，参数不是已证实最优；缺关键输入时style为NULL，不能用0伪造事实。

|问题/case|具体实现及手工可复核示例|阶段测试|
|---|---|---|
|Q4关键维度差异|其他维度一致，频率从目标1变0.5时style=0.8；持有从3600变7200也为0.8；完全一致为1|Q4_POST_01|
|Q6关键维度差异|完全一致为1；持有翻倍为0.8；回撤比翻倍为0.825；归一化波动翻倍为0.875|Q6_POST_01|
|阈值等于/略高|accepted使用style≥阈值，默认0.35；Q4以0.8/0.800001、Q6以0.825/0.825001证明等于保留、略低者过滤|Q4_POST_02/03、Q6_POST_06/07|
|零值|双方持有/回撤/波动为0仍可比较，分母下限避免除零；双方同为0该维match=1，不把缺失NULL当0|Q4_POST_04、Q6_POST_02|
|稳定输出|按final降序、原余弦距离升序、地址升序取TopK；相同输入重复查询不漂移|Q4_POST_05、Q6_POST_05|

过滤后仅剩1～4个就如实返回；全被过滤则NO_DATA；不临时降低阈值凑够5个。similarity始终是原余弦映射，final_score基线等于相似度、优化版等于重排分，不能直接把两种final_score相减解释为质量提升。

#### 8.4.2 Q4/Q6共同证据case

TopK确定后才执行rag_context.sql，对**实际返回集合**计算共同命题；common_features仍表示单个候选与目标接近的特征，不是整组结论。

- Q4：所有候选频率或持有中位数最高/最低比≤1.30，或所有候选活跃比例≥0.5；至少两个候选且相关字段完整。
- Q6：持有中位数接近、所有回撤/投入≤0.20、所有日PnL标准差/投入≤0.10分别形成命题。任一候选回撤0.200001时，不能再声称整组回撤≤0.2；其他有证据命题仍可使用。Q6_POST_03/04直接验证全组覆盖与阈值边界。
- 数量不足、无共同命题或字段缺失时产生GROUP_INSUFFICIENT，不造共同风格。原test_sql_group_rules_require_full_coverage检验单候选退化。

#### 8.4.3 Q5第一名证据与点评case

winner由SQL按PnL与地址选出，不让LLM选择第一名。只有winner的证据ID可进入点评catalog；其余候选仍保留在data排序列表。

|case|SQL命题与输出约束|测试编号|
|---|---|---|
|第一名正收益|WINNER_PROFIT，使用SQL四舍五入展示值，不能推断盈利原因|Q5_POST_01|
|第一名仍亏损|WINNER_LOSS，必须说明仍然亏损，不能把“本组第一”包装成盈利|Q5_POST_02|
|第一名持平|WINNER_BREAKEVEN，表述盈亏平衡|Q5_POST_03|
|收益并列|地址确定第一名，点评证据必须跟随实际第一名|Q5_MID_01|
|优化额外胜率证据|仅optimized且SQL win_rate非NULL时提供WINNER_WIN_RATE；baseline不提供。模型可以选择它，但不保证每次都会使用|上述四个case均在两模式执行，检查命题集合及第一名引用|

两模式可用ROI或样本命题补充，不将“金额第一”推断为ROI最高、胜率最高或未来最好。

#### 8.4.4 三题共用生成、校验和失败处理

Q4～Q6只向rag_summary发送本请求的认证claim_id、受控短句、证据引用及响应Schema；不发送原始用户提示或gold。模型返回summary和1～2个不重复claim_ids；后端要求summary逐字等于授权短句以中文分号连接并以一个句号结束。校验批次/窗口、实际候选、全组覆盖或第一名引用，拒绝额外数字、自由推断、其他请求/示例ID。Q7/Q8原InterpretationPlan不变。

模型超时、JSON错误或文本越界：在预算内修复，耗尽后保留SQL data、partial、analysis=null。Q4和Q6各覆盖timeout及fabrication，不能仅测试Q4就宣称两题降级均通过。来源/快照/数据库失败时不让模型补造答案。

响应meta.rag_mode为baseline/optimized；Q5含source_request_id。优化检索有结果时rag_diagnostics含策略版本、预算、两组查询数、向量/关键词（两路去重）/融合/过滤/返回数量；空结果不伪造阶段计数。监控为真实retrieval.baseline或retrieval.optimized，以及rag.context_build/generate/summary_validate。

<a id="section-8-5"></a>

### 8.5 按case测试：核心代码、用例和直接执行指令

#### 8.5.1 运行方式与范围

以下命令均从仓库根目录执行。SQL/API测试使用scripts/test_rag_modes.py建立独立Unix socket PostgreSQL/pgvector，自动初始化/清理，**不使用业务库或运行中的后端**；需要本机安装PostgreSQL和pgvector。纯单元命令直接pytest，不需数据库。若自行使用SM_TEST_ADMIN_DSN，必须指向隔离测试管理员；数据库用例被skipped不能计作通过。

```bash
# 全部新增逐阶段case
.venv/bin/python scripts/test_rag_modes.py -- -v tests/test_rag_cases.py --tb=short
# 只测一个case；-k对参数化ID筛选，避免zsh的方括号通配
.venv/bin/python scripts/test_rag_modes.py -- -v tests/test_rag_cases.py -k Q4_PRE_01 --tb=short
# 收集ID，不执行SQL
.venv/bin/python -m pytest --collect-only -q tests/test_rag_cases.py
# 完整回归，含小样例、1000条语料、同快照两轮Q4～Q6
.venv/bin/python scripts/test_rag_modes.py
```

新增stage_batch在临时库克隆旧27条、未发布时控制词项/特征，并将向量固定为并列，以隔离某个阶段；发布后才读。缺特征等故障夹具不走正常ETL，不写回1000条主文件，也不代表ETL允许导入不一致向量。probe仅在测试中对生产CTE做只读中间结果检查，预期词项/分数用固定常量人工给定；线上没有任意SQL接口。独立BM25/RRF参考和1000条端到端测试另列，避免仅复制生产SQL“自证”。

测试入口见[逐阶段用例](../tests/test_rag_cases.py)、[双模式及独立评分参考](../tests/test_rag_modes.py)、[生成守卫与降级](../tests/test_rag_baseline.py)、[1000条端到端](../tests/test_wallet_dataset.py)。

#### 8.5.2 Q4逐case测试表

|case编号|阶段/场景|预期与核心断言|核心代码|直接测试指令|
|---|---|---|---|---|
|Q4_PRE_01|检索前：3600秒、频率1、活跃0.5边界|hour/daily/majority，两组词项逐项相等|[similar_optimized.sql](../smart_money_agent/src/smart_money_agent/sql/similar_optimized.sql)：tagged/query_variants|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_cases.py -k Q4_PRE_01`|
|Q4_PRE_02|检索前：3601秒、29/30频率、14/30活跃|day/occasional/minority，边界分档正确|[similar_optimized.sql](../smart_money_agent/src/smart_money_agent/sql/similar_optimized.sql)：tagged/query_variants|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_cases.py -k Q4_PRE_02`|
|Q4_PRE_03|检索前：86401秒|long标签来自真实数据，不因短线问句强写hour|[similar_optimized.sql](../smart_money_agent/src/smart_money_agent/sql/similar_optimized.sql)：tagged|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_cases.py -k Q4_PRE_03`|
|Q4_PRE_04|检索前：持有特征缺失|去掉NULL词；不填holding_hour；最终不造候选|[similar_optimized.sql](../smart_money_agent/src/smart_money_agent/sql/similar_optimized.sql)：array_remove/accepted|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_cases.py -k Q4_PRE_04`|
|Q4_PRE_05|检索前：30D文本与180D参数冲突|NEEDS_CLARIFICATION；未查快照|[routing.py](../smart_money_agent/src/smart_money_agent/routing.py)：Router.resolve|`.venv/bin/python -m pytest -q tests/test_rag_cases.py -k Q4_PRE_05`|
|Q4_MID_01|检索中：两组关键词均无命中|向量路仍进入RRF；隔离阈值0时返回3个而非凑5个|[similar_optimized.sql](../smart_money_agent/src/smart_money_agent/sql/similar_optimized.sql)：vector_top/keyword_top/rrf|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_cases.py -k Q4_MID_01`|
|Q4_POST_01|检索后：频率/持有接近度|完全一致1，频率减半或持有翻倍均0.8，匹配者排前|[similar_optimized.sql](../smart_money_agent/src/smart_money_agent/sql/similar_optimized.sql)：candidates/scored/final|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_cases.py -k Q4_POST_01`|
|Q4_POST_02|检索后：阈值恰为0.8|style=0.8保留，共3个，过滤数0|[similar_optimized.sql](../smart_money_agent/src/smart_money_agent/sql/similar_optimized.sql)：accepted|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_cases.py -k Q4_POST_02`|
|Q4_POST_03|检索后：阈值0.800001|两个0.8候选过滤，保留1个，诊断过滤数2|[similar_optimized.sql](../smart_money_agent/src/smart_money_agent/sql/similar_optimized.sql)：accepted/diagnostics|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_cases.py -k Q4_POST_03`|
|Q4_POST_04|检索后：双方零持有/风险值|无除零，风格分1；NULL与0不同|[similar_optimized.sql](../smart_money_agent/src/smart_money_agent/sql/similar_optimized.sql)：greatest分母下限|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_cases.py -k Q4_POST_04`|
|Q4_POST_05|检索后：各路同分/同距|地址稳定排名，重复查询分数及顺序一致|[similar_optimized.sql](../smart_money_agent/src/smart_money_agent/sql/similar_optimized.sql)：ORDER BY|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_cases.py -k Q4_POST_05`|

Q4混合召回及必要过滤还必须执行8.5.5的独立参考/门禁测试；新case不替代完整RRF与权限检查。

#### 8.5.3 Q5逐case测试表

下表四个编号都参数化baseline/optimized两次执行，既核验共有排序，又核验优化版才出现WINNER_WIN_RATE命题。

|case编号|阶段/场景|预期与核心断言|核心代码|直接测试指令|
|---|---|---|---|---|
|Q5_MID_01|检索中：收益50/50/-10|原3个候选不增不减，亏损保留；并列由地址决定第一名|[rerank.sql](../smart_money_agent/src/smart_money_agent/sql/rerank.sql)：ORDER BY；[storage.py](../smart_money_agent/src/smart_money_agent/storage.py)：query完整集合校验|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_cases.py -k Q5_MID_01`|
|Q5_POST_01|检索后：100/50/-10|WINNER_PROFIT；优化有胜率命题、基线无；所有引用只指第一名|[rag_context.sql](../smart_money_agent/src/smart_money_agent/sql/rag_context.sql)：winner/claims；[rag.py](../smart_money_agent/src/smart_money_agent/rag.py)：catalog_for|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_cases.py -k Q5_POST_01`|
|Q5_POST_02|检索后：-1/-2/-10|WINNER_LOSS；生成句子明确“仍然亏损”|[rag_context.sql](../smart_money_agent/src/smart_money_agent/sql/rag_context.sql)：WINNER_LOSS；[rag.py](../smart_money_agent/src/smart_money_agent/rag.py)：validate_summary|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_cases.py -k Q5_POST_02`|
|Q5_POST_03|检索后：0/-1/-2|WINNER_BREAKEVEN；不误报盈利/亏损|[rag_context.sql](../smart_money_agent/src/smart_money_agent/sql/rag_context.sql)：WINNER_BREAKEVEN|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_cases.py -k Q5_POST_03`|

|case类别|阶段/场景|预期与核心断言|核心代码|直接测试指令|
|---|---|---|---|---|
|Q5来源-01|检索前：显式Q4但只有Q6结果|请求先查Q4，不借用steady|[routing.py](../smart_money_agent/src/smart_money_agent/routing.py)：source_scenarios|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_baseline.py -k test_explicit_q4_does_not_fall_back_to_q6`|
|Q5来源-02|检索前：切换模式后用旧Q4|NEEDS_CLARIFICATION；新模式重查Q4后成功|[routing.py](../smart_money_agent/src/smart_money_agent/routing.py)：current_mode|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_modes.py -k test_mode_switch_requires_fresh_q4_in_same_session`|
|Q5来源-03|检索前：来源本身无向量/候选|NO_DATA而非模式错误，不补候选|[routing.py](../smart_money_agent/src/smart_money_agent/routing.py)：空ids分支|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_reliability.py -k test_q5_after_similar_source_has_no_vector_is_friendly_no_data`|
|Q5来源-04|检索前：跨用户/会话来源|拒绝未授权来源|[storage.py](../smart_money_agent/src/smart_money_agent/storage.py)：Sessions.source|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_reliability.py -k test_candidate_source_rejects_other_owner_or_session`|
|Q5范围-01|检索中：来源仅2个且有亏损|仍是2个，亏损不删，不扩成5个|[rerank.sql](../smart_money_agent/src/smart_money_agent/sql/rerank.sql)；[storage.py](../smart_money_agent/src/smart_money_agent/storage.py)|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag.py -k test_q5_cannot_expand_two_original_candidates_or_drop_a_loss`|
|Q5范围-02|检索中：发布了新活动快照|仍查原批次原集合，不切latest|[routing.py](../smart_money_agent/src/smart_money_agent/routing.py)：snapshot(old batch)|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_reliability.py -k test_q5_keeps_source_wallets_and_snapshot_after_new_publication`|

#### 8.5.4 Q6逐case测试表

|case编号|阶段/场景|预期与核心断言|核心代码|直接测试指令|
|---|---|---|---|---|
|Q6_PRE_01|检索前：86400秒、回撤0.2、波动0.1|day/bounded/bounded，等于阈值不进elevated|[similar_optimized.sql](../smart_money_agent/src/smart_money_agent/sql/similar_optimized.sql)：tagged/query_variants|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_cases.py -k Q6_PRE_01`|
|Q6_PRE_02|检索前：86401秒、回撤0.200001、波动0.100001|long/elevated/elevated，两组词项正确|[similar_optimized.sql](../smart_money_agent/src/smart_money_agent/sql/similar_optimized.sql)：tagged/query_variants|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_cases.py -k Q6_PRE_02`|
|Q6_PRE_03|检索前：持有特征缺失|不造持有标签；关键风格分NULL则不交付|[similar_optimized.sql](../smart_money_agent/src/smart_money_agent/sql/similar_optimized.sql)：array_remove/accepted|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_cases.py -k Q6_PRE_03`|
|Q6_PRE_04|检索前：180D文本与30D参数冲突|NEEDS_CLARIFICATION；未查快照|[routing.py](../smart_money_agent/src/smart_money_agent/routing.py)：Router.resolve|`.venv/bin/python -m pytest -q tests/test_rag_cases.py -k Q6_PRE_04`|
|Q6_MID_01|检索中：关键词无命中|向量兜底真实进入RRF，词项路贡献0|[similar_optimized.sql](../smart_money_agent/src/smart_money_agent/sql/similar_optimized.sql)：keyword_top/rrf|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_cases.py -k Q6_MID_01`|
|Q6_POST_01|检索后：稳健三维分数|持有翻倍0.8、回撤翻倍0.825、归一化波动翻倍0.875|[similar_optimized.sql](../smart_money_agent/src/smart_money_agent/sql/similar_optimized.sql)：style_similarity|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_cases.py -k Q6_POST_01`|
|Q6_POST_02|检索后：零持有/风险值|不除零，双方为0仍可比较|[similar_optimized.sql](../smart_money_agent/src/smart_money_agent/sql/similar_optimized.sql)：greatest分母下限|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_cases.py -k Q6_POST_02`|
|Q6_POST_03|检索后：整组回撤均≤0.2|DRAWDOWN_BOUNDED存在，引用覆盖所有返回候选|[rag_context.sql](../smart_money_agent/src/smart_money_agent/sql/rag_context.sql)：stats/claims|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_cases.py -k Q6_POST_03`|
|Q6_POST_04|检索后：其中一个回撤0.200001|禁止整组回撤bounded命题，其他有据命题仍可用|[rag_context.sql](../smart_money_agent/src/smart_money_agent/sql/rag_context.sql)：stats/claims|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_cases.py -k Q6_POST_04`|
|Q6_POST_05|检索后：各路同分/同距|重复查询地址与分数稳定|[similar_optimized.sql](../smart_money_agent/src/smart_money_agent/sql/similar_optimized.sql)：ORDER BY|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_cases.py -k Q6_POST_05`|
|Q6_POST_06|检索后：阈值恰为0.825|保留1及0.825，过滤0.8，返回2个|[similar_optimized.sql](../smart_money_agent/src/smart_money_agent/sql/similar_optimized.sql)：accepted|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_cases.py -k Q6_POST_06`|
|Q6_POST_07|检索后：阈值0.825001|仅保留1，返回1个，不补候选|[similar_optimized.sql](../smart_money_agent/src/smart_money_agent/sql/similar_optimized.sql)：accepted|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_cases.py -k Q6_POST_07`|

#### 8.5.5 共有门禁、独立参考与生成质量检查

|问题/方法|验证范围|核心代码|直接测试指令|
|---|---|---|---|
|Q4/Q6目标向量缺失（COMMON_PRE_01）|两模式均VECTOR_NOT_FOUND，停止在目标确认，不进入召回|[storage.py](../smart_money_agent/src/smart_money_agent/storage.py)：retrieval.target_vector|`.venv/bin/python -m pytest -q tests/test_rag_cases.py -k COMMON_PRE_01`|
|开关及基线路径|开关优先级、参数范围、请求不可切模式、不同SQL模板；基线不含关键词执行参数|[storage.py](../smart_money_agent/src/smart_money_agent/storage.py)：template_names；settings.py|`.venv/bin/python -m pytest -q tests/test_rag_modes.py -k "switch or process_switch or retrieval_budget or request_cannot or selects_distinct"`|
|Q4：BM25/RRF独立参考|30D独立计算两组词项、BM25、各路预算、RRF、风格分和最终排名，与SQL逐项对照|[similar_optimized.sql](../smart_money_agent/src/smart_money_agent/sql/similar_optimized.sql)：bm25/rrf/scored|`.venv/bin/python scripts/test_rag_modes.py -- -q "tests/test_rag_modes.py::test_sql_bm25_rrf_and_style_scores_match_independent_reference[30]"`|
|Q6：BM25/RRF独立参考|180D独立参考，同上，不借用30D结果|[similar_optimized.sql](../smart_money_agent/src/smart_money_agent/sql/similar_optimized.sql)：bm25/rrf/scored|`.venv/bin/python scripts/test_rag_modes.py -- -q "tests/test_rag_modes.py::test_sql_bm25_rrf_and_style_scores_match_independent_reference[180]"`|
|Q4/Q6必要过滤|错版本、低风格置信度、blocked、ineligible、untrusted不得进入候选，分别覆盖30D/180D|[similar_optimized.sql](../smart_money_agent/src/smart_money_agent/sql/similar_optimized.sql)：profiles/candidates|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_modes.py -k test_optimized_never_relaxes_required_filters`|
|Q4共同证据不足|单候选必须GROUP_INSUFFICIENT，不概括多人共同特点|[rag_context.sql](../smart_money_agent/src/smart_money_agent/sql/rag_context.sql)：stats/claims|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_baseline.py -k test_sql_group_rules_require_full_coverage`|
|三题生成守卫|批次/窗口/数量/引用/用途、重复或其他请求ID、自由数字与无据文本被拒绝|[rag.py](../smart_money_agent/src/smart_money_agent/rag.py)：catalog_for/validate_summary|`.venv/bin/python -m pytest -q tests/test_rag_baseline.py -k "group_context or generated_sentence"`|
|Q4超时/编造|两种失败均partial、原列表保留、analysis为空|[rag.py](../smart_money_agent/src/smart_money_agent/rag.py)：summarize；service.py|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_baseline.py -k "summary_failure_preserves_verified_list and Q4"`|
|Q6超时/编造|单独验证Q6同样降级，不能用Q4测试代替|[rag.py](../smart_money_agent/src/smart_money_agent/rag.py)：summarize；service.py|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_baseline.py -k "summary_failure_preserves_verified_list and Q6"`|
|双模式Q4→Q5→Q6|两模式各实际API/SQL流程，Q5绑定其Q4且30D，Q6为180D；模式及诊断真实|[routing.py](../smart_money_agent/src/smart_money_agent/routing.py)；[storage.py](../smart_money_agent/src/smart_money_agent/storage.py)；[rag.py](../smart_money_agent/src/smart_money_agent/rag.py)|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_rag_modes.py -k test_both_modes_execute_q4_q5_q6_with_original_source`|
|1000条语料同快照两轮|正式两个参照地址，真实ETL后baseline/optimized配对；分别检查契约与独立合成族群P@5/nDCG|[test_wallet_dataset.py](../tests/test_wallet_dataset.py)|`.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_wallet_dataset.py -k test_1000_record_paired_rag_evaluation`|

#### 8.5.6 如何判定测试结果与优化效果

单个case看PASSED及核心断言；ERROR/FAILED需检查具体阶段，SKIPPED不算通过。脚本聚焦单case时只输出该次结果，不再回显未更新的旧配对报告。包含配对评测的运行才汇总本次实际生成的两模式报告。

分三层看证据：逐阶段常量case检查边界与逻辑；独立参考检查BM25/RRF及评分数学；1000条同快照端到端检查正式问句和合成族群相关性。不能把契约100%通过当成检索质量100%，也不能把人为固定风格族群结果推广到真实链上或其他随机种子。真实GLM/Jev、真实Token/成本和人工相关性仍需另做验证。

2026-11-13验证：新增逐阶段文件含33个参数化测试，另补Q6超时/编造两项生成降级测试；隔离PostgreSQL/pgvector完整回归458项通过、11项live_jev未运行。基线和优化各自的Q4～Q6契约检查均3/3通过。范围及复现见[逐阶段验证记录](../reports/rag-stage-cases-20261113.md)。

现有1000条主数据、gold、RAG权重和运行算法在本次文档/测试补充中不改变。运行与配置见[RAG双模式说明](rag_baseline.md)，语料和老数据管理见[1000条数据设计](wallet_test_data.md)。

