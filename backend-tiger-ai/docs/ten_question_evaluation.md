# 十题评测：冻结、建集、单题与多轮执行

> 当前十三题v2已实现：TOP8/TOP3、新目标、Q6/Q8/Q10最多5、Q9每项3合并12。默认试卷`smart-money-thirteen-q-v2`；一键入口支持`--mode baseline/optimized/both`、`--questions`、`--rounds`。当前命令与评分口径见[设计文档11.12](design.md#evaluation-v2)。本次298项后端、48项前端检查通过；正式库试卷已建立，真实模型轮次仅planned。下方旧版本说明以本节为准。


本手册对应 `smart_money_agent.experiment_cli`（2026-11-18）。入口独立于旧 `smart_money_agent.evaluation`，读取 `dataset_cli` 生成的十题 SQL 真值，调用相同的 `POST /v1/chat`，保存实际响应、逐题分类及每轮汇总。以下命令均从 `/Users/your-name/vscode/fin-tiger-ai/backend-tiger-ai` 执行。

推荐一键入口：[先基线、后RAG优化、自动展示逐轮指标与导出CSV（设计文档11.10）](design.md#section-11-10)。准备好标准集及首次setup后，从仓库根目录执行 `AGENT_MODEL_MODE=live .venv/bin/python -m smart_money_agent.eval_suite_cli`；自动生成唯一组名、核验并冻结数据、运行20题并显示每轮表格。

完整10题直接操作入口：[单独基线、单独RAG优化、一次双模式及结果查看（设计文档11.9）](design.md#section-11-9)。

设计文档直接操作入口：[Q4、Q1各自及联合的基线/优化测试与结果查看](design.md#section-11-8)。

单题快速入口：[Q1基线与优化配置](#q1-single-evaluation) · [Q4基线与RAG优化评测](#q4-single-evaluation)。2026-11-19补充，可供成员按题号复制执行；其他成员请先进入自己机器上的smart-money仓库根目录。

## 1. 冻结数据并校验标准答案

```bash
# 首次安装/已有库增量升级，由 smart_money 产品对象所有者执行；可重复执行
.venv/bin/python -m smart_money_agent.experiment_cli setup

# 冻结当前活动批次；会打印 enabled=true 与 batch_id
.venv/bin/python -m smart_money_agent.experiment_cli freeze
.venv/bin/python -m smart_money_agent.experiment_cli status

# 已有 v1 数据集先检查，不要为了评测重新同步钱包数据
.venv/bin/python -m smart_money_agent.dataset_cli validate \
  --dataset-version smart-money-ten-q-v1 --require-fresh \
  --output reports/ten-questions-v1.validation.json
```

不存在标准集时，冻结后执行 [建集手册](evaluation_dataset.md) 的 preview → build → validate。新事实/新规则用新 `--dataset-version`，不覆盖旧版本。Q4按问题正文取最多3个候选，加目标最多4个钱包；Q5最多2个候选，加目标最多3个，原展示说明中数量冲突不进入标准。

冻结是持久数据库开关 `smart_money.eval_freeze.enabled`。freeze/unfreeze 与 ETL 使用相同发布 advisory lock，固定活动 batch。ETL抓取前检查开关，不联系数据源；发布事务内再次检查，防止冻结前已开始的抓取继续发布。数据库 `active_snapshot` 触发器也阻止旧ETL进程更新/删除/插入活动指针。冻结不修改市场事实，不暂停Chatbot查询。

另有进程级 `ETL_SYNC_ENABLED=false`，在连接数据库和联系数据源前拒绝整个 ETL.run；默认 true。数据库 freeze 为 true 时，即使该环境变量为 true 也无法发布。`ETL_SYNC_ENABLED=false` 需在ETL进程配置中设置，不能通过设置AGENT变量替代；已安装数据库冻结时通常无需修改.env。

**冻结不会停止时间流逝**：默认仍执行快照时效及撤销校验。标准批次已超过API实际新鲜度时，在调用模型前拒绝启动评测；应恢复同步、生成新批次和新版本标准集，再重新冻结。

固定历史批次回归可显式设置 `AGENT_SNAPSHOT_FRESHNESS_CHECK_ENABLED=false`，`experiment_cli`、`eval_suite_cli` 和repeat流程使用该策略跳过过期预检；外部API也必须以同一配置重启。未来时间、撤销、活动批次、数据指纹及gold完整性继续检查，冻结保持不变，禁止重写日期或gold以通过检查。默认true；两种RAG模式必须使用相同策略，该字段进入配置兼容性比较。独立 `dataset_cli validate --require-fresh` 仍按显式要求检查新鲜度。启动方法见[设计文档](design.md#snapshot-freshness-switch)。

## 2. 最简单的单轮操作：不需要重启当前服务

`--in-process` 创建真实FastAPI应用，以ASGI方式调用 `/v1/chat`，仍执行鉴权、Jev路由、LangChain编排、SQL、LLM、会话与审计。它不占用当前服务端口，读取同一 `smart_money_agent/.env`；模型是否真实调用由 `AGENT_MODEL_MODE` 决定。`live`会调用已配置Jev/GLM并产生实际用量；`mock`仅验证程序流程，不代表真实模型质量。

```bash
# 第一轮：仅基线，全部10题
.venv/bin/python -m smart_money_agent.experiment_cli run \
  --dataset-version smart-money-ten-q-v1 \
  --run-key ten-baseline-001 --mode baseline --in-process \
  --output reports/ten-baseline-001.json

# 第二轮：仅RAG优化，全部10题
.venv/bin/python -m smart_money_agent.experiment_cli run \
  --dataset-version smart-money-ten-q-v1 \
  --run-key ten-optimized-001 --mode optimized --in-process \
  --output reports/ten-optimized-001.json

# 仅Q1；也可 --questions Q3，或 --questions Q1,Q3,Q6
.venv/bin/python -m smart_money_agent.experiment_cli run \
  --run-key ten-q1-001 --mode baseline --questions Q1 --in-process \
  --output reports/ten-q1-001.json

# 同一命令执行：基线3轮＋优化3轮，共60次接口调用
.venv/bin/python -m smart_money_agent.experiment_cli run \
  --run-key ten-pair-001 --mode both --rounds 3 --in-process \
  --output reports/ten-pair-001.json
```

run-key为实验组名；程序形成 `组名:baseline:1` 等唯一运行键。再次执行必须改组名，例如001改002，避免覆盖旧结果。`--questions`支持all、Q1、Q1,Q3以及1,3；每轮分母是选定问题数量，不强行除以10。每个问题使用独立的request_id/session_id；Q8携带明确钱包和180天窗口，现有实现可直接取SQL事实，不依赖某轮先前的会话。当前Q9是全库独立筛选，不依赖Q6。

连续多轮调用仍受真实限流约束；默认IP每分钟60次，已有前端请求也可能占额度。可在本机专用评测环境显式设置AGENT_IP_RATE_PER_MINUTE和AGENT_PRINCIPAL_RATE_PER_MINUTE，并让受测HTTP服务/两种模式保持相同值；也可等待限流窗口恢复后用新的run-key执行。评测器不绕过429，发生时按FN记录。

每轮开始前和结束后都核验标准集、冻结开关、活动批次、源表指纹、SQL规则及新鲜度。比较两种模式时固定全部配置，只切换RAG开关；Q1—Q3、Q7—Q9不会因此启用向量检索。

<a id="q1-single-evaluation"></a>

### 2.1 Q1：基线与优化配置的单题评测

Q1：**最近30天Solana已实现盈亏TOP3的钱包地址？**

先完成第1节的setup、freeze及标准集validate。以下命令使用默认 `smart_money_agent/.env` 中的连接与密钥，显式指定真实模型模式；live会产生模型调用用量，无需启动或重启当前后端。需要仅做模拟流程验证时，将 `AGENT_MODEL_MODE=live` 改为 `mock`，并标记为模拟结果。

```bash
cd /Users/your-name/vscode/fin-tiger-ai/backend-tiger-ai

# Q1基线评测，只执行一题
AGENT_MODEL_MODE=live \
.venv/bin/python -m smart_money_agent.experiment_cli run \
  --dataset-version smart-money-ten-q-v1 \
  --run-key q1-baseline-20261119-001 \
  --mode baseline --questions Q1 --in-process \
  --output reports/q1-baseline-20261119-001.json

# 查看Q1基线结果，并导出报告
.venv/bin/python -m smart_money_agent.experiment_cli report \
  --run-key q1-baseline-20261119-001 \
  --output reports/q1-baseline-20261119-001.report.json
```

```bash
# Q1优化配置评测，只执行一题
AGENT_MODEL_MODE=live \
.venv/bin/python -m smart_money_agent.experiment_cli run \
  --dataset-version smart-money-ten-q-v1 \
  --run-key q1-optimized-20261119-001 \
  --mode optimized --questions Q1 --in-process \
  --output reports/q1-optimized-20261119-001.json

# 查看Q1优化配置结果，并导出报告
.venv/bin/python -m smart_money_agent.experiment_cli report \
  --run-key q1-optimized-20261119-001 \
  --output reports/q1-optimized-20261119-001.report.json
```

**Q1是SQL排行榜查询，不经过RAG。** optimized在此用于验证“打开RAG优化开关后，Q1仍能正确回答”，不能用来证明RAG检索质量提升；Q1响应中的meta.rag_mode可以为空。实际RAG对照使用下面的Q4，以及Q5/Q6。

Q1两种报告都查看 `runs[].cases[].evaluation.category`、`mismatches`；汇总分别位于 `aggregate.baseline.metrics` 和 `aggregate.optimized.metrics`。完整正确的一题应为TP=1、FP=FN=TN=0，accuracy、precision、recall、f1均为1。该例不是已执行的真实模型得分。

<a id="q4-single-evaluation"></a>

### 2.2 Q4：基线与RAG优化的单题评测及结果查看

标准集中的Q4：**帮我找最多3个与钱包 rbY9uPFtANocAM59coSXdFoX1yeHD6Bw9XKX9RvDsUR 最近30天交易表现最接近的钱包，并用一句话总结它们的共同表现。**

`--questions Q4`会读取eval_dataset中本版本已保存的Q4问题及SQL答案，不需要再手工输入问题或先执行Q1；目标钱包另列data.target，最多3个候选列在data.items中。

**执行前检查：**使用第1节命令确认已安装评测增量结构、已冻结当前批次、`smart-money-ten-q-v1`校验通过且快照未过期。两种模式使用同一标准集、批次、模型及其他配置，只切换mode。若团队已新建标准集版本，下面两条run命令须一起替换dataset-version，不能只改其中一轮。

#### 第一步：执行Q4基线并查看结果

```bash
cd /Users/your-name/vscode/fin-tiger-ai/backend-tiger-ai

# 基线：只执行Q4，保存逐题结果及汇总
AGENT_MODEL_MODE=live \
.venv/bin/python -m smart_money_agent.experiment_cli run \
  --dataset-version smart-money-ten-q-v1 \
  --run-key q4-baseline-20261119-001 \
  --mode baseline \
  --questions Q4 \
  --in-process \
  --output reports/q4-baseline-20261119-001.json

# 之后随时可重新读取数据库中的结果
.venv/bin/python -m smart_money_agent.experiment_cli report \
  --run-key q4-baseline-20261119-001 \
  --output reports/q4-baseline-20261119-001.report.json
```

#### 第二步：执行Q4的RAG优化版并查看结果

```bash
# 优化版：只执行Q4，其他配置与基线保持一致
AGENT_MODEL_MODE=live \
.venv/bin/python -m smart_money_agent.experiment_cli run \
  --dataset-version smart-money-ten-q-v1 \
  --run-key q4-optimized-20261119-001 \
  --mode optimized \
  --questions Q4 \
  --in-process \
  --output reports/q4-optimized-20261119-001.json

# 查看优化版结果
.venv/bin/python -m smart_money_agent.experiment_cli report \
  --run-key q4-optimized-20261119-001 \
  --output reports/q4-optimized-20261119-001.report.json
```

`--in-process`通过同一个真实FastAPI `/v1/chat` 接口执行，不占现有端口，程序按 `--mode` 设置RAG开关；无需额外设置AGENT_RAG_OPTIMIZATION_ENABLED，也无需重启前端或现有后端。若改用已启动服务器的 `--base-url`，必须按第4节先切换并重启对应模式的服务。

#### 第三步：阅读结果和确认模式

命令在终端打印报告，同时保存到对应reports文件。`report`只读取已落库的结果，不重新调用模型。

|报告位置|基线/优化应查看的内容|
|---|---|
|`runs[].status`|完整执行应为completed；该状态只说明流程完成，不代表答案正确|
|`runs[].config_snapshot.questions`|应只有Q4，本轮评测分母为1|
|`runs[].config_snapshot.mode`|基线baseline，优化optimized|
|`runs[].cases[].evaluation.category`|最终TP、FP或FN；Q4没有Q7/Q10固定标签例外|
|`runs[].cases[].evaluation.mismatches`|字段、排序、数量、模式等差异路径；完全匹配为空列表|
|`runs[].cases[].evaluation.http_status` / `error_type`|定位接口错误、超时或非JSON等失败|
|`runs[].cases[].evaluation.elapsed_ms`|该次调用总耗时，单位毫秒；单次耗时不足以证明性能提升|
|`aggregate.baseline.metrics`|基线的TP/FP/FN/TN、accuracy、precision、recall、f1|
|`aggregate.optimized.metrics`|优化版相同指标；另一个未执行模式的metrics为空属正常|

Q4比较目标及候选钱包地址、候选顺序/数量、PnL、ROI、胜率、交易次数、余弦相似度/距离及窗口/批次；原始余弦浮点值容差为1e-9。说明文字不做自动相等判定，需要另外审核。完全匹配为TP；有结构但值不对/字段缺失为FP；超时、报错、无有效数据为FN。

**正确结果示例，仅用于解释：**单独Q4完全匹配时，TP=1，FP=FN=TN=0，四项指标均为1（100%）。分母为0的指标返回null。命令退出0只表示评测流程完成，不能代替查看category和mismatches。

报告JSON不包含完整model_output；如需看Chatbot实际答案、实际RAG模式及检索诊断，在自己的数据库客户端执行以下只读SQL：

```sql
SELECT r.run_key, r.config_snapshot->>'mode' AS configured_mode,
       x.model_output->'meta'->>'rag_mode' AS actual_rag_mode,
       x.model_output->'meta'->'rag_diagnostics' AS rag_diagnostics,
       x.evaluation->>'category' AS category,
       x.evaluation->'mismatches' AS mismatches,
       d.ground_truth->'expected_response'->'data' AS expected_data,
       x.model_output AS actual_response
FROM smart_money.eval_runs r
JOIN smart_money.eval_results x USING(run_id)
JOIN smart_money.eval_dataset d USING(case_version_id)
WHERE r.config_snapshot->>'group_key' IN (
    'q4-baseline-20261119-001', 'q4-optimized-20261119-001'
) AND d.case_id='Q4'
ORDER BY r.run_key;
```

正常有结果时，actual_rag_mode应分别为baseline、optimized；评分器也会自动校验。优化版可用rag_diagnostics观察候选数量、过滤数量等；基线或无数据/错误响应中的诊断可以为空，不要仅靠该字段判定成功。

两种模式都采用四指标原始余弦作为最终排序，默认阈值下返回相同钱包、同为TP是可能且正常的；不要为展示优化效果而改变标准答案。要评估召回质量、说明质量或性能，还需更多固定问题和重复样本，不能只比较单题F1。

需要在一个报告内查看Q4两种模式，也可使用新run-key执行：

```bash
AGENT_MODEL_MODE=live \
.venv/bin/python -m smart_money_agent.experiment_cli run \
  --dataset-version smart-money-ten-q-v1 \
  --run-key q4-paired-20261119-001 \
  --mode both --questions Q4 --in-process \
  --output reports/q4-paired-20261119-001.json

.venv/bin/python -m smart_money_agent.experiment_cli report \
  --run-key q4-paired-20261119-001 \
  --output reports/q4-paired-20261119-001.report.json
```

两条独立run命令各建一个实验组；both命令才在同一实验组中保存配对关系和两种模式汇总。比较时始终固定批次、标准集、模型与其他配置。

#### 重跑和常见启动问题

|情况|处理|
|---|---|
|run-key已存在|每位成员使用独立名称或新编号，将命令、报告路径和查询中的001一致改为002等；不要覆盖他人或历史轮次|
|未冻结|完成第1节setup后执行freeze，确认固定批次与标准集一致|
|snapshot_freshness失败|冻结不会延长有效期；恢复同步、生成新批次与新版本标准集，再冻结/校验，两种模式使用同一新版本|
|active_snapshot/源指纹校验失败|当前数据与标准答案不再对应，先建立并核验新的标准集，不能直接复用旧答案|
|planned配置/代码不一致|重新创建新run-key的计划/运行，不修改已有冻结配置|
|需要暂停测试并恢复同步|使用第7节unfreeze；该命令本身不发起链上数据同步|

## 3. 先配置两轮，再分别手工启动

```bash
# 只向eval_runs配置基线/优化各一轮；向eval_results预建pending记录，不调用Chatbot
.venv/bin/python -m smart_money_agent.experiment_cli plan \
  --run-key ten-manual-001 --mode both \
  --output reports/ten-manual-001.plan.json

# 从上一条输出中复制baseline的run_id；不要把占位符原样执行
.venv/bin/python -m smart_money_agent.experiment_cli run \
  --run-id <baseline_run_id> --in-process

# 再复制optimized的run_id，独立执行优化轮
.venv/bin/python -m smart_money_agent.experiment_cli run \
  --run-id <optimized_run_id> --in-process

# 查看配置、每题结果、每轮与按模式/题号汇总
.venv/bin/python -m smart_money_agent.experiment_cli report \
  --run-key ten-manual-001 --output reports/ten-manual-001.report.json
```

`plan --questions Q3 --rounds 2`也支持先配置部分题。配对计划中同轮优化记录的compare_to_run_id引用基线。manifest、配置和hash不能变更；计划之后代码或配置变化，执行前拒绝并要求新计划。

## 4. 测试已启动的HTTP服务：需要匹配模式后重启

连接现有前端所用后端时使用 `--base-url`。先在服务终端Ctrl+C停止旧服务，再执行对应模式命令；不要同时占用同一个端口。

```bash
# 服务终端：基线
AGENT_MODEL_MODE=live AGENT_DEMO_MODE=false AGENT_INPUT_GUARD_ENABLED=true \
AGENT_ROUTER_TRUST_ENV=true AGENT_ROUTER_TIMEOUT=10 \
AGENT_RAG_OPTIMIZATION_ENABLED=false \
.venv/bin/python -m smart_money_agent

# 测试终端：配置应与上面的服务一致
AGENT_MODEL_MODE=live AGENT_DEMO_MODE=false AGENT_INPUT_GUARD_ENABLED=true \
AGENT_ROUTER_TRUST_ENV=true AGENT_ROUTER_TIMEOUT=10 \
.venv/bin/python -m smart_money_agent.experiment_cli run \
  --run-key ten-http-baseline-001 --mode baseline --base-url http://127.0.0.1:8000 \
  --output reports/ten-http-baseline-001.json
```

优化模式：停止服务，把启动命令最后的 `AGENT_RAG_OPTIMIZATION_ENABLED=false` 改为 `true` 后重启；测试命令改为 `--mode optimized` 和新的 `--run-key ten-http-optimized-001`。单题仍可加 `--questions Q3`。现有HTTP服务器一次只有一种模式，故不支持 `--base-url` 配合自动 `--mode both`；自动双模式使用in-process。

HTTP执行前访问受保护的 `/health/ready`，使用.env中的ready_key（x-service-key），对照API实际rag_mode、模型/超时等非敏感配置、模型端点hash、代码hash和batch_id，即使只测Q1也能发现服务模式没切换。未升级的旧服务没有这些证据，会拒绝开始，不会把未验证的模式记作正确实验。接口API key默认取本地Settings中的第一个；可通过环境 `EVAL_API_KEY` 指定。所有命令都不打印密钥或DSN。

## 5. 判定口径与落库

这是项目约定的四桶业务计数，**不是标准二分类混淆矩阵**。“答了但答错”的可回答问题记FP，因此Precision/Recall/F1按该项目口径计算。

|分类/策略|当前实现|
|---|---|
|TP|预期可回答，声明的结构化业务字段、钱包顺序/数量、窗口与批次均符合标准|
|FP|返回了结构化结果，但值不一致、字段缺失、排序不正确、钱包超出允许范围等|
|FN|接口报错、超时、非JSON、无有效data，或标准应有钱包却返回空集合|
|TN|预期不可回答且实际UNKNOWN_INTENT、unknown状态、没有钱包数据；保留为observed_category|
|Q7例外|最终category固定TP，即使实际失败；保留实际observed_category和forced=true|
|Q10例外|最终category固定FN，即使实际正确兜底；保留observed_category=TN和forced=true|

特殊化规则只在评分器生效，不篡改SQL标准答案、不伪造Chatbot输出，也不将人工审核标为通过。Q7/Q10免人工；其他文字仍为pending，数值通过不代表文字正确。

比较范围：Q1/Q2按顺序检查排名/地址/PnL及结构化业务字段，Q3同理检查胜率；Q4/Q5检查target及候选顺序、四指标、余弦相似度/距离；Q8检查指定钱包180天四指标；Q9检查按SQL条件选出的有序四指标清单。数值使用Decimal比较，`420.0`和`420.000`相等，NULL与0不同；余弦浮点误差允许绝对值1e-9，其余数值精确相等。动态ID、链接、证据ID及文字不参与答案相等判断。

Q6是约束验收：返回1—3个互异代表、都在原Top20且向量可用，四指标与SQL事实一致，features仅含对应四指标。**不要求优化版与基线代表地址完全相同**；差异化是否充分与两句话是否合理仍需看文字/人工复核。该分数只证明业务正确性，不能单凭它宣称RAG召回质量提升。

模型文字生成失败但SQL结构化结果正确的partial，可判TP并保留实际降级状态，文字仍待审。预期合法空集合且实际NO_DATA相符，可判TP；应有数据却为空才是FN。

|指标|公式|含义|
|---|---|---|
|Accuracy|(TP+TN)/(TP+FP+FN+TN)|所有已选问题中按当前策略判正确的比例|
|Precision|TP/(TP+FP)|给出的结构化答案是否准确|
|Recall|TP/(TP+FN)|按本项目计数，成功给出正确答案相对于正确答案与未答之和|
|F1|2TP/(2TP+FP+FN)|综合Precision与Recall|

分母为0时写JSON null，不写100%。即使其余八题实际全对且Q10正确兜底，由于固定规则，一轮十题也将是TP=9、FP=0、FN=1、TN=0，Accuracy=0.9、Precision=1、Recall=0.9、F1≈0.947368。强制策略下不存在“十题全部正确所以四项100%”的结论。

|表/字段|保存内容|
|---|---|
|eval_dataset|10题及冻结SQL标准，沿用既有版本，不改写|
|eval_runs|一轮一行，planned→running→completed/interrupted；dataset_manifest/hash、config_snapshot/hash、配对运行|
|eval_results.model_output|接口真实JSON；错误/非JSON时保留状态与错误类型，无伪造标准输出|
|eval_results.evaluation|category、observed_category、forced、差异JSON路径、HTTP状态、错误类型、耗时、请求/会话ID、文字待审标记|
|eval_results.score|TP/TN为1，其余0；不把该分数称为人工质量评分|
|eval_summaries.metrics|每轮overall和逐题TP/FP/FN/TN、四指标、forced_count、executed_count、observed_counts|
|eval_freeze|持久enabled、固定batch_id与操作时间；不是向量表|

多轮report按模式和题号从已落库明细再汇总，使用累计计数计算指标，不简单平均每轮比例；中断轮也列入已完成落库的统计并标记不可用于正式对比，尚未执行的planned轮不会伪装为0分完成轮。正常取消/异常会将未执行题记为FN（Q7/Q10仍按固定策略），保留executed=false，固定计划分母。SIGKILL/数据库断连无法保证收尾，此时running/pending状态会暴露在report，必须新建运行，不能直接当作完整一轮。组内批次/题目/config不兼容时保留逐轮结果，拒绝混算总体率。

评测程序不直接写钱包/向量，也不给sm_eval会话写权限；**被测API仍正常写chat_sessions、conversation_logs、审计和限流记录**，用本次request/session ID关联。市场数据与eval表分工明确；要求连会话也隔离时，应在独立评测库运行同一API，不要声称在业务库调用API完全无写入。

## 6. 验证指令与数据检查

```bash
# 真实PostgreSQL/pgvector＋真实FastAPI/SQL；上游模型为mock，不使用业务库
.venv/bin/python scripts/test_rag_modes.py -- -q \
  tests/test_experiment_cli.py tests/test_dataset_cli.py \
  tests/test_etl.py tests/test_shared_schema.py --tb=short

# 全量隔离回归
.venv/bin/python scripts/test_rag_modes.py -- -q --tb=short
```

|测试重点|预期|
|---|---|
|冻结/恢复|抓取前与发布锁内双重拒绝；数据库阻止旧ETL切活动指针；unfreeze恢复幂等ETL|
|两模式各两轮|40次真实/v1/chat应用调用、4条run、40条result、每轮11条summary|
|Q1/Q3子集＋CLI子进程|仅两条结果，分母2；独立命令输出/落库一致|
|错误/缺字段/NULL/排序|分别FN/FP；NULL不等于0，数值格式差异不误报|
|Q6不同代表|池内且四指标相符可通过；池外/数值错误失败|
|特殊Q7/Q10|固定分类与实际分类同时保存，强制数量2|
|配置/模式错误|执行前拒绝，run仍planned，不消费题目|
|中断|未完成题不会从分母消失，报告标记interrupted|
|重复run-key|不覆盖旧轮；需要新的组名|

可通过自己的数据库客户端执行以下只读SQL（替换组名），交叉检查落库；JSON文件不是唯一依据：

```sql
SELECT run_id,run_key,status,batch_id,config_snapshot->>'mode' AS mode
FROM smart_money.eval_runs
WHERE config_snapshot->>'group_key'='ten-pair-001' ORDER BY run_key;

SELECT r.run_key,d.case_id,x.status,x.evaluation->>'observed_category' AS observed,
       x.evaluation->>'forced' AS forced,x.evaluation->'mismatches' AS mismatches
FROM smart_money.eval_results x JOIN smart_money.eval_runs r USING(run_id)
JOIN smart_money.eval_dataset d USING(case_version_id)
WHERE r.config_snapshot->>'group_key'='ten-pair-001' ORDER BY r.run_key,d.case_id;

SELECT r.run_key,s.scope_key,s.expected_count,s.passed_count,s.metrics
FROM smart_money.eval_summaries s JOIN smart_money.eval_runs r USING(run_id)
WHERE r.config_snapshot->>'group_key'='ten-pair-001' AND s.scope_key='overall';
```

命令退出码0表示配置/执行/报告流程完成，**不代表答案全对**；应看metrics及mismatches。配置、连接、执行前校验失败退出2。逐题接口失败会落库FN并继续，整轮正常完成后仍退出0。

## 7. 测完恢复数据同步

```bash
.venv/bin/python -m smart_money_agent.experiment_cli unfreeze
.venv/bin/python -m smart_money_agent.experiment_cli status
```

如果另外设置过ETL_SYNC_ENABLED=false，恢复调度/ETL进程时还需改回true并重启。unfreeze不会自行请求Dune或立刻同步；发布新批次后旧数据集仍保留，但不能作为新批次的当前API对照。
