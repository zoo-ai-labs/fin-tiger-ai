# 原问题重复测试与Langfuse看板操作指南

设计与统计定义见[设计12.7](design.md#repeat-monitoring)。本版支持冻结试卷中的Q4/Q5/Q6/Q8/Q9/Q10。题号对应试卷里的完整原问题，不改写提示词和标准答案。

## 选择新鲜试卷

在项目根目录执行。将占位符替换为已建立的当前试卷版本；不能假定历史v3/v4快照今天仍然新鲜。

```bash
cd /Users/your-name/vscode/fin-tiger-ai/backend-tiger-ai
REPEAT_DATASET_VERSION='YOUR_FRESH_DATASET_VERSION'

.venv/bin/python -m smart_money_agent.dataset_cli validate \
  --dataset-version "$REPEAT_DATASET_VERSION" --require-fresh

# 可选：查看所选题号对应的原问题与标准答案。
.venv/bin/python -m smart_money_agent.dataset_cli export \
  --dataset-version "$REPEAT_DATASET_VERSION" --output reports/repeat-dataset.json
```

若报`active_snapshot,snapshot_freshness`，按[设计11.12](design.md#section-11-12)先解冻、同步源、冻结并建立新版本试卷，不覆盖旧gold。冻结不停止24小时新鲜度门禁，重复测试命令不会自动刷新业务数据。

## 一键重复Q10：基线10次＋优化10次

```bash
AGENT_MODEL_MODE=live \
AGENT_ROUTER_TRUST_ENV=true \
AGENT_ROUTER_TIMEOUT=10 \
AGENT_LANGFUSE_ENABLED=true \
AGENT_LANGFUSE_CAPTURE_CONTENT=true \
AGENT_LANGFUSE_EXPERIMENTS_ENABLED=true \
.venv/bin/python -m smart_money_agent.repeat_cli \
  --dataset-version "$REPEAT_DATASET_VERSION" \
  --questions Q10 --repeats 10 --mode both
```

地址及Key沿用私有`smart_money_agent/.env`。不需启动或重启8000端口服务，命令在进程内创建两种应用配置并调用同一`/v1/chat`接口。前端服务当前RAG开关不影响这次测试。

执行顺序为`baseline:1 → optimized:1 → baseline:2 → optimized:2 → …`。每题每次使用新请求、新会话，保持相同初始条件。每模式10次，共20次业务请求，每次可能有多个模型调用；live会产生真实费用。交替执行不消除缓存、网络及模型服务负载波动，不保证优化必然更快或省Token。

|目的|替换最后一行参数|
|---|---|
|Q8两种模式|`--questions Q8 --repeats 10 --mode both`|
|Q9两种模式|`--questions Q9 --repeats 10 --mode both`|
|Q8/Q9/Q10共同测试|`--questions Q8,Q9,Q10 --repeats 10 --mode both`，共60次请求|
|仅重复基线|`--questions Q10 --repeats 10 --mode baseline`|
|仅重复优化|`--questions Q10 --repeats 10 --mode optimized`|
|暂不自动建看板|追加`--no-dashboard`，仍保存统计并按配置上传实验|

重复次数是每种模式2—100次。单模式批次的配对收益为N/A；自动配对比较优先在同一`--mode both`批次执行。默认自动生成唯一实验组run-key。如指定`--run-key repeat-q10-01`，下一次必须换新名称，不覆盖历史结果。

原suite入口也支持`--questions Q10 --rounds 10 --mode both --execution-order alternating --dashboard`，同样须指定新鲜试卷版本及上述Langfuse配置。suite不指定顺序时保留“先全部基线，再全部优化”的历史默认行为。

## 本地结果与Langfuse页面

终端打印实验组名称及目录`reports/evaluations/<run-key>/`。

|文件|内容|
|---|---|
|`summary.md`|原逐轮业务指标＋实际正确率、结果一致率、耗时、Token和配对收益|
|`repeat_statistics.json`|每题/模式的分布、有效数、覆盖率、配对收益及逐次明细|
|`repeat_samples.csv`|每次模式/轮次、成功/正确/一致、耗时、用量完整性、trace_id；空值不是0|
|`report.json`|原始问题及答案、实际分类、完整monitoring、跨轮统计和云端状态|
|`langfuse_dashboard.json`|看板名称、dashboard_id和创建/失败状态|
|`plan.json`|冻结计划及执行顺序，execution_order_policy为alternating|

在正确Langfuse项目打开 **Dashboards → `RAG原问题重复测试 · <run-key>`**，每题展示：

- 执行次数：计划、已执行、未执行、失败及正确次数。
- 质量：实际正确率、模式内结果一致率、失败率。
- 覆盖率：执行、实际评分、完整Token用量的覆盖情况。
- 性能：请求中位数/P95、检索及SQL中位数、请求/检索时间趋势。
- 消耗：平均输入/输出/总Token及总Token时间趋势。
- 配对收益：提速/省Token比例、有效配对数及正确性退化次数。

比例为0—1，0.8即80%。设置时间范围覆盖测试日期，并选择正确环境。时间趋势按Langfuse时间桶聚合，短时间内多次请求可能合并；不能把曲线点数当成轮次数，精确逐轮值看CSV或Experiments。

进入 **Experiments**，选择`<run-key>:baseline:N`与`<run-key>:optimized:N`并点Compare，查看原问题、实际答案及评分，再进入Trace分析SQL、检索、LLM、重试和异常。

## 如何解释结果

- 正确性使用实际observed_category，不使用强制TP/FN演示标签；描述性文字仍需另审。
- 模式内一致率以有效结构化结果众数为参考，失败不算一致成功；一致不代表正确。仅一次计划执行时一致率为N/A。
- 正确率和一致率保留计划分母，同时展示未执行及评分覆盖率；全部无实际评分时正确率为N/A。
- 耗时分布只统计成功请求；配对提速/省Token进一步要求双方实际正确。快速失败不算改善，相等不是改善。
- Token仅统计成功且usage_complete=true的样本；缺失不算0。mock通常没有供应商Token，N/A正常。诊断Scores不是额外计费用量。
- Q8跨模式钱包变化可能代表质量改善；Q9/Q10更关注精确结果不变的效率收益。Q10检索更快、Token不变是正常结果。
- 少量重复的P95和改善比例仅作探索性参考。本版不自动推断统计显著性，也未包括同义表达、不同历史或负载测试。

Scores通过批次哈希隔离，不混入其它实验。逐次评分绑定原请求根节点，summary仅绑定每题/模式最后一次已执行Trace，避免重复加总；原始数据仍存现有评测表，跨轮统计保存在报告与Scores，没有新增钱包业务表。

## 重导出、补传与恢复

```bash
# 仅从数据库重算本地结果，不重新调用模型。
.venv/bin/python -m smart_money_agent.repeat_cli report --run-key YOUR_RUN_KEY

# 从本地报告补传Scores并创建/复用看板，不连接数据库、不重新调用模型。
.venv/bin/python -m smart_money_agent.repeat_dashboard \
  --report-file reports/evaluations/YOUR_RUN_KEY/report.json

# 仅检查看板定义，不连接数据库和云端。
.venv/bin/python -m smart_money_agent.repeat_dashboard \
  --report-file reports/evaluations/YOUR_RUN_KEY/report.json --spec-only
```

云端失败非零退出，原业务结果与本地统计保留，修复权限/连接后补传，无需再次付费调用模型。Score ID稳定，补传更新而非累加。看板使用Langfuse SDK unstable dashboard/widgets接口，创建后GET回读才报告成功；只管理本批次专属对象，不设置项目首页或删除其它看板。若版本不兼容、权限不足、同名组件被修改或并发重复创建导致回读异常，会明确失败。

Scores异步索引可能短暂延迟，“配置已回读”不代表数据立即全部可见。未执行项不会伪造Trace；部分上传失败时不发布伪完整汇总。历史Trace缺少v4属性时，先按[设计12.6](design.md#langfuse-rag-comparison)执行显式`--recover-traces`，再补传。

## 验证指令

```bash
# 无云端写入、无真实模型调用；缺少测试库时数据库项明确skipped。
.venv/bin/python -m pytest -q tests/test_repeat_monitoring.py --tb=short

# 一次性本机PG/pgvector：实际SQL和API，不读取业务DSN。
.venv/bin/python scripts/test_rag_modes.py -- -q \
  tests/test_repeat_monitoring.py tests/test_eval_suite_cli.py \
  tests/test_langfuse_comparison.py tests/test_langfuse_v4.py \
  tests/test_observability.py tests/test_experiment_cli.py --tb=short
```

2026-11-26使用已有Q10单次基线历史报告验证了云端评分上传与看板创建/回读，未重新调用模型或修改业务数据库。该历史报告不作为多轮稳定性或优化收益的证据。

本次上述隔离回归共104项通过，ruff通过，包含Q9/Q10各两种模式各两次的真实API/SQL调用。云端已创建8组件历史基线看板（dashboard_id=`cmwxng5e1008rad0d0t8cr4op`）；其后Metrics查询两次连接超时，未据此宣称评分已全部可查询。已有历史九问测试`test_multi_round_evaluation.py`仍把Q3断言为TOP5，与当前TOP3不一致，本次未修改该历史用例，未把它算入104项通过结果。
