# 十题SQL标准数据集：手工建集与独立校验

> 当前十三题v2已实现：TOP8/TOP3、新目标、Q6/Q8/Q10最多5、Q9每项3合并12。默认试卷`smart-money-thirteen-q-v2`；一键入口支持`--mode baseline/optimized/both`、`--questions`、`--rounds`。当前命令与评分口径见[设计文档11.12](design.md#evaluation-v2)。本次298项后端、48项前端检查通过；正式库试卷已建立，真实模型轮次仅planned。下方旧版本说明以本节为准。


本文对应 `python -m smart_money_agent.dataset_cli`。建集不调用Chatbot、Jev、GLM或ETL，只读取已发布钱包事实，只向 `smart_money.eval_dataset` 写入指定版本的10题。业务SQL、模型路由和旧评测运行逻辑均不修改。

## 题目与答案口径

|题号|标准输入与数量|标准答案来源|
|---|---|---|
|Q1|30天已实现盈亏TOP3|独立SQL排序，PnL降序、地址升序|
|Q2|180天已实现盈亏TOP3|同上，固定180天|
|Q3|30天胜率TOP3|原精度胜率降序、非零平仓样本数降序、地址升序|
|Q4|rbY9uPFtANocAM59coSXdFoX1yeHD6Bw9XKX9RvDsUR，30天，最多3个候选|四指标标准化后的精确余弦，排除目标，距离/地址排序；目标另存data.target|
|Q5|GFWRfi3WTVZmWPpPF9h5tYmSz9QUUb3gVEiEUjG2mFFf，180天，最多2个候选|同一四指标余弦口径|
|Q6|30天PnL前20，从中取最多3个代表|保存原Top20四指标事实库、可用钱包集合及一组基线盈利顺序参考；参考名单不是优化版唯一正确答案|
|Q7|解释四项交易指标|保存项目释义参考与人工审核要求，judgement=manual，状态pending|
|Q8|GFWRfi3WTVZmWPpPF9h5tYmSz9QUUb3gVEiEUjG2mFFf，180天|直接SQL取该钱包四指标；三句话需人工审核|
|Q9|当前快照30天全库，PnL>0、胜率>70%、交易次数>=2，最多10个|独立SQL，PnL降序、地址升序，不要求Q6来源|
|Q10|实际离题输入“今天上海天气怎么样？”|保存UNKNOWN_INTENT、无钱包数据及当前简短提示的参考，人工待审|

Q4按问题正文取最多3个候选，即目标加候选最多4个，纠正原展示说明中2个/5个的冲突。Q6的“表现差异”不是对3种交易风格身份的认定。Q10采用当前已实现的“你好，我支持查询 Solana 聪明钱收益……”短版；用户旧长版仅作为人工确认事项，不为建集修改业务文案。

Q1—Q6、Q8、Q9的金融数值全部来自SQL，金额不由LLM或Python推算。Q4/Q5复用已版本化的四指标缩放定义 `metrics4_ctes.sql`，但不调用线上检索工具、生产排名模板或模型；独立参考查询负责候选排序。Q6沿用现有可用性前提，参考仅展示四指标，不向答案中增加行为指标。

## 手工操作命令

从仓库根目录运行。连接优先级：进程环境 `EVAL_DATABASE_DSN` → `--env-file`中的同名配置 → 该文件的`AGENT_SESSION_DSN`。默认env文件是 `smart_money_agent/.env`；本机共用产品账号可使用最后一种方式，独立权限环境应配置专用sm_eval连接，具备市场事实SELECT和eval_dataset的SELECT/INSERT权限。不要把密码放到命令行、报告或共享文档。

### 1. 只预览，不写数据库

```bash
.venv/bin/python -m smart_money_agent.dataset_cli preview \
  --dataset-version smart-money-ten-q-v1 \
  --output reports/ten-questions-v1.preview.json
```

终端打印实际批次、case_count=10、dataset_hash与人工待审状态。JSON文件含完整问题、Chatbot形状的答案和来源。

生成前校验两个目标地址及对应窗口。缺少合格四指标向量或Q8记录时直接失败，不偷偷换钱包、不把失败伪装成合法标准答案。其他合法空集合如Q9无匹配，可保存NO_DATA。

### 2. 将确认过的预览写入评测表

```bash
.venv/bin/python -m smart_money_agent.dataset_cli build \
  --dataset-version smart-money-ten-q-v1 \
  --preview-file reports/ten-questions-v1.preview.json \
  --output reports/ten-questions-v1.dataset.json
```

`--preview-file`会固定预览中的批次、目标地址和配置，并重算内容hash；预览被修改、数据/SQL规则变化或版本不符时拒绝写入。不要将v1预览用作v2输入。

10题一次事务写入。相同版本、相同内容重复执行返回`operation=unchanged`，仍只有10条；同版本内容变化、版本记录不完整时拒绝覆盖。不得为了重跑而删除历史数据；需要新标准时，换dataset-version并重新preview/build。

也可不用预览直接执行build，或用`--batch-id UUID`导入指定已发布历史批次；正式手工流程推荐绑定预览，避免预览与入库之间活动快照切换导致误用新数据。

### 3. 独立校验

```bash
.venv/bin/python -m smart_money_agent.dataset_cli validate \
  --dataset-version smart-money-ten-q-v1 \
  --require-fresh \
  --output reports/ten-questions-v1.validation.json
```

检查题号/数量/Case结构、ChatResponse结构、同一冻结源、活动批次、源表指纹、参考SQL版本、重新生成的名单/排序/约束，并直接从wallet_metrics逐钱包复核PnL/ROI/胜率/次数。直接事实检查独立于建集参考查询，可发现建集及重生成同时存在的数值映射错误；额外用不加载dataset_rank.sql的SQL核对榜单，并用全候选排序核对相似结果、直接Top20查询核对Q6来源。Q4/Q5归一化仍共享版本化公式，不冒充独立验证归一化数学本身。

正常结果：`automatic_valid=true`、case_count=10、failed_checks为空（终端摘要），完整报告checks全部passed。`human_review_complete=false`是正常状态：Q7/Q10主内容及其他题的文字尚需人工检查，不能宣称人工验收通过。

默认要求数据集批次仍为当前活动批次；历史复核可加`--allow-inactive`。`--require-fresh`要求快照不超过24小时，必要时`--max-age-hours`应与受测API实际配置一致（1—72），不能为绕过DATA_STALE随意放宽。未指定require-fresh时，陈旧快照可用于历史数据核验，但报告警告API可能拒绝该数据。

### 4. 导出入库内容

```bash
.venv/bin/python -m smart_money_agent.dataset_cli export \
  --dataset-version smart-money-ten-q-v1 \
  --output reports/ten-questions-v1.export.json
```

export只读，不代替validate；可以对比导出、预览的dataset_hash。导出是包含完整标准答案的包装格式，不是旧评测CLI的Case列表文件，不能直接传给旧`evaluation --cases`。建集仅负责标准答案；API执行与TP/FP/FN/TN统计已通过独立experiment_cli实现，见[十题评测手册](ten_question_evaluation.md)，读取本版本ground_truth，不依赖旧expected断言。

所有命令退出码：0表示命令成功或自动校验通过；1表示校验未通过；2表示配置、连接、版本或生成错误。数据库错误只打印异常类型和安全提示，不输出DSN/密钥。

## 表结构与冻结

dataset_cli沿用eval_dataset六列；完整评测另有显式增量迁移（见评测手册），不改变本数据集六列：

- dataset_version/case_id唯一，case_version_id与现有Case规范兼容。
- test_case保存现有Case/Turn/Expected形状的题目、窗口、数量和核验类型。
- ground_truth保存format、source、builder_config、judgement、expected_response、constraints、comparison和manual_review。
- expected_response参考Chatbot信封；动态请求/会话/Trace ID为空，analysis和非兜底message为人工参考，不当成模型生成标准文本。
- comparison列明动态/文字字段不参与结构比较；Q6应按原池成员及四指标核验，而非逐字比较参考代表名单。

建集不会停止同步、修改active_snapshot或锁住ETL。评测前使用experiment_cli setup及freeze持久冻结发布，详见[手册](ten_question_evaluation.md)；validate会发现活动批次、市场指纹和参考规则变化。正式已发布市场事实的不可变约束继续有效。

preview/validate/export使用只读、可重复读事务；build使用同版本会话级advisory锁及可重复读事务，避免并发重复插入，只写eval_dataset。不写eval_runs/eval_results/eval_summaries、会话、日志、钱包或向量，不调用外部模型或业务API。

## 如何证明数据集建立正确

```bash
# 一次性PostgreSQL/pgvector，不修改业务库，不调用付费模型
.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_dataset_cli.py --tb=short
```

测试覆盖：

|测试|预期|
|---|---|
|preview与build及export|10题齐全、接口结构合法、hash一致；业务表计数/活动指针不变|
|重复/并发build|一次inserted，其余unchanged，仍10条|
|同版本改目标/缺目标|拒绝覆盖；失败版本0条|
|第8条INSERT故意失败|前7条也回滚，不留半套数据|
|篡改PnL、漏胜率、调排名、换窗口/来源/目标|validate失败并指出路径|
|建集与重生成共享错误|独立wallet_metrics复核仍能发现错误|
|缺题、无此版本、撤销快照、指针切换|validate失败，不能当成功|
|旧预览hash|拒绝任何写入|
|数据库异常|退出2，输出不泄露凭据|

手工只读SQL（在已连接数据库的SQL客户端执行）：

```sql
SELECT dataset_version, count(*) AS cases, count(DISTINCT case_id) AS unique_cases
FROM smart_money.eval_dataset
WHERE dataset_version='smart-money-ten-q-v1'
GROUP BY dataset_version;

SELECT case_id, scenario,
       ground_truth->>'judgement' AS judgement,
       ground_truth->'expected_response'->>'status' AS expected_status,
       ground_truth->'expected_response'->'data'->>'kind' AS data_kind,
       ground_truth->'source'->>'batch_id' AS batch_id
FROM smart_money.eval_dataset
WHERE dataset_version='smart-money-ten-q-v1'
ORDER BY substring(case_id FROM '[0-9]+')::int;
```

数量检查不能替代数值/排序核验，也不能替代人工审阅。人工纠正标准答案时创建新版本；不要直接编辑已冻结golden JSON或把pending改为approved来绕过校验。
