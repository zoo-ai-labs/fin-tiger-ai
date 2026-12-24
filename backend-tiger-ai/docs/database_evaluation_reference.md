# 数据库与评测实施参考

本文承接[设计文档第 10、11 章](design.md#section-10)移出的实施细节，供开发、测试和迁移时查阅。正文保留核心关系与业务流程，本参考保留目标字段契约、读写流程、迁移约束及详细评测规则。

**状态：当前mock实现与后续评测目标参考。** 新安装以 `database/current/` 为准；[数据库字典](database_dictionary.md)和 `database/*.sql` 是历史基线。本参考的完整实验字段/租约/人工审核策略属于扩展目标，实际首版字段以当前DDL为准，默认多轮九问运行已提供；不能据此宣称真实模型/检索对照实验已完成。

- [当前存储分工与逐表清单](design.md#storage-boundary)：所有表均在PostgreSQL，当前仅 `wallet_vectors.behavior_vector vector(16)` 使用pgvector；含当前脚本入口、索引状态和共库适配边界。
- [目标字段定义](#target-fields)：含七张业务表和四张评测表。
- 第 2—4 节：九问查询、会话恢复与评测的详细读写流程。
- [迁移、权限与保留策略](#migration)。
- 第 6—11 节：基准、扩展对照实验、[配置快照](#evaluation-config)、执行恢复、评分与回归门禁。

<a id="target-fields"></a>

## 1. 完整字段定义

以下列出本版七张业务表及四张评测表的目标字段契约；保留表沿用原定义，合并表按下文调整。现有 [DDL](../database/001_schema.sql) 与[独立字典](database_dictionary.md)尚为优化前基线，不能用于直接初始化目标结构；实施迁移时须同步更新 SQL、查询模板、权限、测试、字典生成器与字典。列定义保留精确类型、默认值、生成表达式、主外键和 CHECK；`NOT NULL` 或主键列必填，其他列可空；未写 DEFAULT 的普通列无显式默认值（可空列省略时为 NULL，必填列需赋值）。GENERATED/IDENTITY 列由数据库生成，调用方不能自行写入计算值。所有时间为 `timestamptz`，连接统一 UTC，展示时再换时区。

|通用类型|定义与使用规则|
|---|---|
|`business.solana_address`|`varchar(44)`，CHECK base58 字符且长度 32..44；应用另做 base58 解码恰好 32 字节的校验；地址区分大小写|
|`business.finite_amount`|`numeric(38,12)`，CHECK 拒绝 NaN、Infinity、-Infinity；非负与否由各字段附加约束确定，PnL 允许负数|
|`business.unit_ratio`|`numeric(12,9)`，CHECK 在 [0,1]；用于置信度、覆盖率与评测分数|
|`vector(16)`|pgvector 固定 16 维、非零行为向量；维度/标准化规则变更需 feature_version 和相应迁移，不与在线文本 embedding 混用|
|JSONB 与数值序列化|数据库仅做下列基本结构 CHECK；完整内容由应用 JSON Schema/ETL 门禁校验。对外金额用十进制字符串，ROI/胜率按比值保存，不把 NULL 当 0|

### 1.1 当前安装与会话持久化

2026-11-18现行增量：smart_money.eval_freeze持久控制评测冻结；eval_results新增evaluation JSONB，eval_summaries新增metrics JSONB，详见[十题评测手册](ten_question_evaluation.md)。下文business/evaluation命名和目标字段为历史目标参考，当前落地schema及14张物理表以database/current/001_schema.sql为准。

当前SQL见 `database/current/001_schema.sql` 和 `002_roles.sql`，创建七张业务表、五张评测表与两张smart_money运维计数/版本表。在线使用LangChain Core SingleAgent，会话恢复依据业务请求账本，不建立额外框架状态表或状态写账号。

旧版框架结构仅保留于历史 `database/` 脚本及[归档文档](archive/database-baseline-20261030.md)。旧库数据不自动删除，退出旧服务后可由管理员运行 `database/current/003_decommission_legacy.sql` 撤销旧权限。

### 1.2 业务核心表

#### business.wallet_metrics

存储归属：**关系型数据库（PostgreSQL）**，不含 pgvector 向量列。

Dune 返回已核验的指标分子/分母、计数和原始特征，本地按固定公式生成 ROI/胜率并校验一致性，不从逐笔交易计算 PnL 或持有时长。必要核心指标不满足契约时跳过对应不可信记录并记质量报告，不填0伪装有效；标签由受控规则或已审核来源维护。原始特征无法提供时保留缺失原因。

|字段|完整列定义（含类型、默认值与约束）|含义|
|---|---|---|
|batch_id|`uuid NOT NULL REFERENCES business.data_batches(batch_id)`|原子发布快照|
|wallet_address|`business.solana_address NOT NULL`|钱包|
|window_days|`smallint NOT NULL CHECK (window_days IN (30,180))`|30D/180D 分别聚合|
|realized_pnl_sol|`business.finite_amount NOT NULL`|平仓净盈亏含已分摊 Gas|
|invested_capital_sol|`business.finite_amount NOT NULL CHECK (invested_capital_sol >= 0)`|窗口内全部有效买入本金，非净流入|
|roi|`numeric GENERATED ALWAYS AS (realized_pnl_sol / NULLIF(invested_capital_sol,0)) STORED`|比值，非百分数|
|winning_closes|`integer NOT NULL CHECK (winning_closes >= 0)`|净 PnL 大于零|
|losing_closes|`integer NOT NULL CHECK (losing_closes >= 0)`|净 PnL 小于零|
|breakeven_closes|`integer NOT NULL CHECK (breakeven_closes >= 0)`|净 PnL 等于零，不计胜率分母|
|closed_trades|`integer GENERATED ALWAYS AS (winning_closes + losing_closes) STORED`|非零收益有效平仓样本数|
|win_rate|`numeric GENERATED ALWAYS AS (winning_closes::numeric / NULLIF(winning_closes + losing_closes,0)) STORED`|[0,1]，无样本 NULL|
|trade_count|`integer NOT NULL CHECK (trade_count >= 0)`|有效买卖事件总数，非币种数|
|token_count|`integer NOT NULL CHECK (token_count >= 0)`|窗口交易 mint 去重数量|
|active_days|`integer NOT NULL CHECK (active_days BETWEEN 0 AND window_days)`|UTC 活跃天数|
|median_holding_seconds|`numeric(24,6) CHECK (median_holding_seconds >= 0 AND median_holding_seconds <> 'NaN'::numeric)`|持有时间中位数|
|daily_pnl_stddev_sol|`business.finite_amount CHECK (daily_pnl_stddev_sol >= 0)`|含零交易日的日已实现 PnL 波动|
|realized_max_drawdown_sol|`business.finite_amount CHECK (realized_max_drawdown_sol >= 0)`|累计已实现曲线回撤，非总资产回撤|
|data_coverage|`business.unit_ratio NOT NULL`|完整可用事件占候选事件比例|
|labels|`jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(labels) = 'object')`|受控标签键→标签详情对象；同批次同窗口的多标签及证据唯一来源|
|short_term_confidence|`business.unit_ratio GENERATED ALWAYS AS ((labels #>> '{short_term,confidence}')::numeric) STORED`|短线标签置信度，无该标签为 NULL，供过滤/融合，调用方不写入|
|steady_confidence|`business.unit_ratio GENERATED ALWAYS AS ((labels #>> '{steady,confidence}')::numeric) STORED`|稳健标签置信度，无该标签为 NULL，与短线标签可同时存在|
|is_blocked|`boolean GENERATED ALWAYS AS (labels ? 'blocked') STORED`|blocked 标签存在即阻断 eligible，与标签置信度无关|
|features|`jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(features) = 'object')`|16 维原始行为特征、缺失标记及必要证据；原始特征版本由同批次 data_batches.feature_version 确定，不依赖向量行存在|
|eligible|`boolean NOT NULL DEFAULT false`|成本/价格/质量达到展示准入|
|exclusion_reasons|`text[] NOT NULL DEFAULT '{}'`|不准入原因|
|computed_at|`timestamptz NOT NULL DEFAULT now()`|计算时间|

表级约束：
```sql
PRIMARY KEY (batch_id, wallet_address, window_days)
CHECK (winning_closes + losing_closes + breakeven_closes <= trade_count)
CHECK (token_count <= trade_count)
CHECK (NOT eligible OR NOT is_blocked)
CHECK (labels - ARRAY['short_term','steady','ordinary','suspected_bot','blocked','unknown']::text[] = '{}'::jsonb)
CHECK (NOT (labels ? 'short_term') OR short_term_confidence IS NOT NULL)
CHECK (NOT (labels ? 'steady') OR steady_confidence IS NOT NULL)
```

labels 的每个值必须是 `{confidence, evidence, label_version, source_updated_at}` 对象：confidence 为 [0,1] 数值，evidence 为证据数组，版本非空、时间为有时区的来源时间。由固定 JSON Schema/受控 ETL 校验所有标签，生成列仅加速常用条件并约束这两类置信度；不得把多标签压成单个 trader_type。只按生成列判断风格资格，不展开多标签后重复钱包。Q3不使用标签分组，Q8不输出身份类型。

features 使用固定字段契约保存原始值及 missing_reasons；缺失维度为 JSON null/明确缺失标记，禁止补 0。有指标无向量时 Q7/Q8 直接读取本表已有事实；向量生成准入独立于指标展示准入。新增业务稳定字段使用有类型的普通列，证据和可变特征保留 JSONB，不把金额/胜率等核心筛选值改成自由 JSON。

#### business.wallet_vectors

存储归属：**向量存储（同一 PostgreSQL 数据库内的 pgvector 扩展）**。仅 `behavior_vector vector(16)` 为向量列，其余列为普通关系型字段。

|字段|完整列定义（含类型、默认值与约束）|含义|
|---|---|---|
|batch_id|`uuid NOT NULL`|必须与指标同一批次|
|wallet_address|`business.solana_address NOT NULL`|钱包|
|window_days|`smallint NOT NULL`|特征统计窗口|
|feature_version|`text NOT NULL`|离线标准化工件版本|
|behavior_vector|`vector(16) NOT NULL CHECK (vector_norm(behavior_vector) > 0)`|固定 16 维行为向量，非在线文本 embedding|
|document_terms|`text[] NOT NULL`|离线分词/受控词项，供真正 BM25|
|document_text|`text NOT NULL`|程序模板生成特征证据，不含自由提示词|
|trusted|`boolean NOT NULL DEFAULT false`|通过来源与注入过滤|
|created_at|`timestamptz NOT NULL DEFAULT now()`|离线生成时间|

表级约束：
```sql
PRIMARY KEY (batch_id, wallet_address, window_days)
FOREIGN KEY (batch_id, wallet_address, window_days) REFERENCES business.wallet_metrics(batch_id, wallet_address, window_days)
```

#### business.conversation_logs

存储归属：**关系型数据库（PostgreSQL）**，不含 pgvector 向量列。

|字段|完整列定义（含类型、默认值与约束）|含义|
|---|---|---|
|request_id|`uuid PRIMARY KEY`|前端请求幂等键|
|session_id|`uuid NOT NULL REFERENCES business.chat_sessions(session_id)`|会话归属|
|request_hash|`text NOT NULL`|同 request_id 不同内容拒绝|
|turn_no|`integer NOT NULL CHECK (turn_no > 0)`|会话内序号|
|input_text|`text NOT NULL CHECK (length(input_text) <= 4000)`|脱敏用户输入|
|context_summary|`jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(context_summary) = 'object')`|仅意图/实体/引用，供最近5轮|
|intent|`text CHECK (intent IN ('rank_query','similar_wallet','wallet_evaluate','unknown'))`|四选一路由|
|batch_id|`uuid REFERENCES business.data_batches(batch_id)`|本次固定快照|
|response_payload|`jsonb`|经校验最终输出/原始结构化降级数据，不回灌模型上下文|
|status|`text NOT NULL CHECK (status IN ('running','completed','failed','cancelled'))`|请求状态|
|error_code|`text`|对外安全错误码|
|trace_id|`text`|Langfuse 关联|
|created_at|`timestamptz NOT NULL DEFAULT now()`|接收时间|
|completed_at|`timestamptz`|终止时间|

表级约束：
```sql
UNIQUE (session_id, turn_no)
CHECK ((status = 'running') = (completed_at IS NULL))
```

### 1.3 业务支撑表

#### business.data_batches

存储归属：**关系型数据库（PostgreSQL）**，不含 pgvector 向量列。

|字段|完整列定义（含类型、默认值与约束）|含义|
|---|---|---|
|batch_id|`uuid PRIMARY KEY DEFAULT gen_random_uuid()`|不可变快照批次标识|
|source|`text NOT NULL DEFAULT 'dune' CHECK (source = 'dune')`|首版唯一链上来源|
|chain|`text NOT NULL DEFAULT 'solana' CHECK (chain = 'solana')`|单链限制|
|as_of|`timestamptz NOT NULL`|UTC 00:00，窗口统一右开边界；买入日聚合按同一日期截断|
|source_watermark|`timestamptz NOT NULL`|上游完整数据水位|
|source_executions|`jsonb NOT NULL CHECK (jsonb_typeof(source_executions) = 'array')`|query_id/execution_id/sql_hash|
|metric_version|`text NOT NULL`|指标口径版本|
|feature_version|`text NOT NULL`|向量特征与标准化版本|
|status|`text NOT NULL CHECK (status IN ('loading','validated','published','failed'))`|发布状态|
|quality_report|`jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(quality_report) = 'object')`|行数/缺失/去重等质量报告|
|created_at|`timestamptz NOT NULL DEFAULT now()`|创建时间|
|published_at|`timestamptz`|发布提交时间|

表级约束：
```sql
CHECK (source_watermark >= as_of)
CHECK (as_of = date_trunc('day', as_of AT TIME ZONE 'UTC') AT TIME ZONE 'UTC')
CHECK ((status = 'published') = (published_at IS NOT NULL))
```

#### business.active_snapshot

存储归属：**关系型数据库（PostgreSQL）**，不含 pgvector 向量列。

|字段|完整列定义（含类型、默认值与约束）|含义|
|---|---|---|
|singleton|`boolean PRIMARY KEY DEFAULT true CHECK (singleton)`|全库唯一当前指针|
|batch_id|`uuid NOT NULL REFERENCES business.data_batches(batch_id)`|已发布批次，发布服务校验状态|
|updated_at|`timestamptz NOT NULL DEFAULT now()`|原子切换时间|

#### business.chat_sessions

存储归属：**关系型数据库（PostgreSQL）**，不含 pgvector 向量列。

|字段|完整列定义（含类型、默认值与约束）|含义|
|---|---|---|
|session_id|`uuid PRIMARY KEY`|FastGPT会话UUID，绑定API主体|
|principal_id|`text NOT NULL`|API key 映射主体，由服务端赋值|
|created_at|`timestamptz NOT NULL DEFAULT now()`|创建时间|
|expires_at|`timestamptz NOT NULL`|会话保留截止|

表级约束：
```sql
CHECK (expires_at > created_at)
```

#### business.application_logs

存储归属：**关系型数据库（PostgreSQL）**，不含 pgvector 向量列。

|字段|完整列定义（含类型、默认值与约束）|含义|
|---|---|---|
|log_id|`bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY`|日志键|
|event_id|`uuid NOT NULL UNIQUE DEFAULT gen_random_uuid()`|文件spool补写幂等事件键|
|request_id|`uuid`|可选请求关联；故障时允许无主记录|
|level|`text NOT NULL CHECK (level IN ('DEBUG','INFO','WARNING','ERROR'))`|分级日志|
|event_name|`text NOT NULL`|稳定事件枚举命名|
|safe_details|`jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(safe_details) = 'object')`|脱敏信息，无密钥/完整提示词|
|created_at|`timestamptz NOT NULL DEFAULT now()`|时间|

### 1.4 评测业务表（四表目标方案）

粒度约定：`eval_dataset` 一行是一个**用例版本**，不是整套数据集的表头；`dataset_name + dataset_version` 标识集合，`case_version_id` 标识集合内具体记录。`eval_runs` 一行是一轮实验，`eval_results` 一行是该轮的一个用例结果，`eval_summaries` 一行是该轮的一个统计范围。这里的实验“轮次”与用例内多轮对话的 turn 是两个维度。

#### evaluation.eval_dataset

存储归属：**关系型数据库（PostgreSQL）**，不含 pgvector 向量列。

|字段|类型 / 默认值 / 可空性|定义与作用|
|---|---|---|
|case_version_id|`uuid PRIMARY KEY DEFAULT gen_random_uuid()`|用例版本记录 ID，供结果稳定引用|
|dataset_name|`text NOT NULL`|数据集名称，如 smart_money_regression|
|dataset_version|`text NOT NULL`|冻结集合版本；同一版本下允许多条不同 case|
|case_id|`text NOT NULL`|稳定逻辑用例编号，跨版本用于追踪真值变更|
|scenario|`text NOT NULL`|受控统计类别：Q1—Q9、unknown、security、system|
|case_type|`text NOT NULL`|single_turn / multi_turn / adversarial / system|
|tags|`text[] NOT NULL DEFAULT '{}'`|smoke、boundary、no_data 等筛选标签|
|batch_id|`uuid NOT NULL REFERENCES business.data_batches(batch_id)`|真值对应的冻结业务快照|
|metric_version|`text NOT NULL`|真值指标口径，须与该批次一致|
|feature_version|`text NOT NULL`|真值特征版本，须与该批次一致|
|test_case|`jsonb NOT NULL`，对象|有序 turns、输入/参数、期望 intent/scenario、会话隔离角色与断言关联；多轮整体保存|
|ground_truth|`jsonb NOT NULL`，对象|独立 SQL/fixture/人工审核的真值；单轮集合用 items，多轮用带 turn_no 的 turns；含允许/禁止结论和证据|
|tolerances|`jsonb NOT NULL DEFAULT '{"sol_abs":"0.000000001","ratio_abs":"0.000001","relative":"0.000001"}'`，对象|数值容差，不适用于地址、mint、拼写或筛选边界|
|grading_policy|`jsonb NOT NULL`，对象|硬性断言、分项权重、适用指标、人工审核要求和空 gold 规则|
|provenance|`jsonb NOT NULL DEFAULT '{}'`，对象|独立参考 SQL/fixture 的版本及 hash、来源批次、审核证据；基线模型输出不能充当 gold|
|case_hash|`char(64) NOT NULL`|规范化用例、真值、容差、评分策略及版本内容的 SHA-256；冻结时生成并复核|
|status|`text NOT NULL DEFAULT 'draft'`|draft / frozen / retired|
|review_status|`text NOT NULL DEFAULT 'pending'`|not_required / pending / approved / rejected，表示真值审核|
|reviewer|`text NULL`|真值审核人|
|review_notes|`text NULL`|审核说明|
|created_at|`timestamptz NOT NULL DEFAULT now()`|创建时间|
|frozen_at|`timestamptz NULL`|冻结时间；冻结后内容不可原地改写|

目标表级约束：

```sql
UNIQUE (dataset_name, dataset_version, case_id)
UNIQUE (case_version_id, dataset_name, dataset_version, batch_id)
CHECK (scenario IN ('Q1','Q2','Q3','Q4','Q6','Q5','Q7','Q8','Q9','unknown','security','system'))
CHECK (case_type IN ('single_turn','multi_turn','adversarial','system'))
CHECK (status IN ('draft','frozen','retired'))
CHECK (review_status IN ('not_required','pending','approved','rejected'))
CHECK ((status IN ('frozen','retired')) = (frozen_at IS NOT NULL))
CHECK (status = 'draft' OR review_status IN ('not_required','approved'))
CHECK (case_hash ~ '^[0-9a-f]{64}$')
CHECK (jsonb_typeof(test_case) = 'object' AND jsonb_typeof(ground_truth) = 'object')
CHECK (jsonb_typeof(tolerances) = 'object' AND jsonb_typeof(grading_policy) = 'object')
CHECK (jsonb_typeof(provenance) = 'object')
```

draft 可编辑；frozen 后仅允许受控 retired 状态变更，新增/改写真值须创建新 dataset_version。已有运行始终按 manifest 引用原用例版本；数据源被撤销时须中止相关运行，不能仅靠 retired 标记继续使用失效事实。冻结保护由数据库触发器/受控写入过程实现，普通 UPDATE 权限不足以保证不可变。

#### evaluation.eval_runs

存储归属：**关系型数据库（PostgreSQL）**，不含 pgvector 向量列。

|字段|类型 / 默认值 / 可空性|定义与作用|
|---|---|---|
|run_id|`uuid PRIMARY KEY DEFAULT gen_random_uuid()`|一次运行的不可变 ID|
|experiment_key|`text NOT NULL`|同一组实验标识，区分不同日期或不同数据集的实验|
|run_key|`text NOT NULL`|组内唯一名称，如 run_baseline、run_llm_new、run_vector_no_filter|
|round_no|`integer NOT NULL CHECK (round_no > 0)`|实验执行轮次，与对话 turn_no 无关|
|compare_to_run_id|`uuid NULL REFERENCES evaluation.eval_runs(run_id)`|对照运行；初始基线为空，后续两轮默认均指向基线|
|dataset_name|`text NOT NULL`|选用的数据集名称|
|dataset_version|`text NOT NULL`|选用的冻结数据集版本；此列不是到 eval_dataset 的单列外键|
|batch_id|`uuid NOT NULL REFERENCES business.data_batches(batch_id)`|本轮固定业务快照，所有入选用例必须一致|
|metric_version|`text NOT NULL`|本轮固定指标版本|
|feature_version|`text NOT NULL`|本轮固定特征版本|
|dataset_manifest|`jsonb NOT NULL`，数组|按 case_version_id 排序的精确清单，记录 case_version_id、case_hash、scenario；不使用每次重算的动态标签查询代替|
|dataset_hash|`char(64) NOT NULL`|上述清单及数据版本的规范化 SHA-256，用于验证样本/真值相同|
|expected_case_count|`integer NOT NULL CHECK (expected_case_count > 0)`|冻结清单条数，一个多轮 case 只计一次|
|config_snapshot|`jsonb NOT NULL`，对象|完整有效配置：代码/依赖、prompt、路由/推理实际模型及参数、SQL、向量策略、预算、随机性、评分器和门禁；详见 8|
|config_hash|`char(64) NOT NULL`|完整有效配置的规范化 SHA-256；不包含密钥|
|allowed_changes|`text[] NOT NULL DEFAULT '{}'`|相对对照的可变配置路径白名单；实际 diff 必须完全落在其中|
|scorer_version|`text NOT NULL`|评分器/断言执行器版本，与配置快照对应|
|status|`text NOT NULL DEFAULT 'draft'`|draft / queued / running / awaiting_review / completed / failed / cancelled|
|failure_reason|`text NULL`|运行准备、配置门禁或基础设施失败原因；用例断言失败不写成运行基础设施失败|
|created_by|`text NOT NULL`|创建人/受控流水线身份|
|created_at|`timestamptz NOT NULL DEFAULT now()`|创建时间|
|started_at|`timestamptz NULL`|开始执行时间|
|completed_at|`timestamptz NULL`|运行终态时间|

目标表级约束：

```sql
UNIQUE (experiment_key, run_key)
UNIQUE (run_id, dataset_name, dataset_version, batch_id)
CHECK (compare_to_run_id IS NULL OR compare_to_run_id <> run_id)
CHECK (status IN ('draft','queued','running','awaiting_review','completed','failed','cancelled'))
CHECK ((status IN ('completed','failed','cancelled')) = (completed_at IS NOT NULL))
CHECK (status NOT IN ('running','awaiting_review','completed') OR started_at IS NOT NULL)
CHECK (jsonb_typeof(dataset_manifest) = 'array')
CHECK (jsonb_array_length(dataset_manifest) = expected_case_count)
CHECK (jsonb_typeof(config_snapshot) = 'object')
CHECK (dataset_hash ~ '^[0-9a-f]{64}$' AND config_hash ~ '^[0-9a-f]{64}$')
```

draft→queued 时受控事务校验 manifest 无重复、每条用例已冻结且审核通过、版本/快照一致、hash 匹配，并为每个条目创建一条 queued 结果。之后不可更改 manifest、配置、对照关系及评分器；重跑必须新增 run_id/run_key。对照必须为同 experiment、同 dataset_hash 和数据版本的已完成运行；校验不允许自引用或形成比较环。上述跨表/不可变规则由迁移中的触发器/受控过程与 Runner 门禁共同落实，普通 CHECK 不能完成。

#### evaluation.eval_results

存储归属：**关系型数据库（PostgreSQL）**，不含 pgvector 向量列。

|字段|类型 / 默认值 / 可空性|定义与作用|
|---|---|---|
|result_id|`uuid PRIMARY KEY DEFAULT gen_random_uuid()`|单个用例执行结果 ID|
|run_id|`uuid NOT NULL`|所属运行，通过下述复合外键关联 eval_runs|
|case_version_id|`uuid NOT NULL`|执行的冻结用例版本，通过下述复合外键关联 eval_dataset|
|dataset_name|`text NOT NULL`|复合外键成员，防止跨数据集写入|
|dataset_version|`text NOT NULL`|复合外键成员，防止运行混入其他真值版本|
|batch_id|`uuid NOT NULL`|复合外键成员，须同时匹配运行和用例的业务快照|
|session_id|`uuid NULL`|该 case 的隔离测试会话，逻辑关联 chat_sessions；不同 run/case 不复用|
|request_refs|`jsonb NOT NULL DEFAULT '[]'`，数组|逐 turn 的 request_id、trace_id 与角色标识；隔离类用例可记录多个主体/会话|
|status|`text NOT NULL DEFAULT 'queued'`|queued / running / awaiting_review / passed / failed / error / cancelled / skipped|
|attempt_count|`integer NOT NULL DEFAULT 0 CHECK (attempt_count >= 0)`|基础设施恢复尝试次数；不能为拿高分反复抽取模型答案|
|lease_token|`uuid NULL`|领取任务的 fencing token，只有持有当前 token 的 worker 可提交|
|lease_expires_at|`timestamptz NULL`|租约到期时间，支持心跳及崩溃回收|
|model_output|`jsonb NULL`，对象|有序 turns 中的实际结构化响应，不复制冻结真值，不保存隐藏推理|
|assertion_results|`jsonb NOT NULL DEFAULT '[]'`，数组|逐断言的 expected/actual 引用、通过标记、分项得分及原因，保留必要失败/重试证据|
|retrieval_diagnostics|`jsonb NOT NULL DEFAULT '{}'`，对象|Q4/Q6 受控候选 ID、截断标记、阶段计数、过滤原因及最终合格数；用于定位 no_filter 影响|
|score|`business.unit_ratio NULL`|0..1；未评为 NULL，所有硬性断言/必要审核通过才可记 1|
|recall_at_k|`business.unit_ratio NULL`|仅 Q4/Q6 且 gold 非空时适用，其他场景/空 gold 为 NULL|
|latency_ms|`bigint NULL CHECK (latency_ms >= 0)`|整个 case 的端到端耗时，多轮包括全部 turn 与重试|
|usage|`jsonb NOT NULL DEFAULT '{}'`，对象|路由/推理 token、可得费用、计价版本；未知成本为 NULL，不伪造为 0|
|error_code|`text NULL`|执行失败或断言失败分类；预期 error 响应本身不自动判执行失败|
|review_status|`text NOT NULL DEFAULT 'not_required'`|not_required / pending / approved / rejected，表示本次输出审核|
|reviewer|`text NULL`|本次结果审核人|
|review_notes|`text NULL`|本次结果审核说明|
|created_at|`timestamptz NOT NULL DEFAULT now()`|运行入队时预建明细的时间|
|started_at|`timestamptz NULL`|开始执行时间|
|completed_at|`timestamptz NULL`|终态提交时间|

目标表级约束：

```sql
UNIQUE (run_id, case_version_id)
FOREIGN KEY (run_id, dataset_name, dataset_version, batch_id)
  REFERENCES evaluation.eval_runs(run_id, dataset_name, dataset_version, batch_id)
FOREIGN KEY (case_version_id, dataset_name, dataset_version, batch_id)
  REFERENCES evaluation.eval_dataset(case_version_id, dataset_name, dataset_version, batch_id)
CHECK (status IN ('queued','running','awaiting_review','passed','failed','error','cancelled','skipped'))
CHECK (review_status IN ('not_required','pending','approved','rejected'))
CHECK ((status IN ('passed','failed','error','cancelled','skipped')) = (completed_at IS NOT NULL))
CHECK (status NOT IN ('running','awaiting_review','passed','failed','error') OR started_at IS NOT NULL)
CHECK (status NOT IN ('passed','failed','error','cancelled','skipped') OR score IS NOT NULL)
CHECK (status <> 'passed' OR (score = 1 AND review_status IN ('not_required','approved')))
CHECK (status <> 'passed' OR model_output IS NOT NULL)
CHECK (status <> 'awaiting_review' OR (review_status = 'pending' AND model_output IS NOT NULL))
CHECK (status <> 'failed' OR score < 1)
CHECK (status NOT IN ('error','cancelled','skipped') OR score = 0)
CHECK ((status = 'running' AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL)
    OR (status <> 'running' AND lease_token IS NULL AND lease_expires_at IS NULL))
CHECK (model_output IS NULL OR jsonb_typeof(model_output) = 'object')
CHECK (jsonb_typeof(request_refs) = 'array' AND jsonb_typeof(assertion_results) = 'array')
CHECK (jsonb_typeof(retrieval_diagnostics) = 'object' AND jsonb_typeof(usage) = 'object')
```

两条复合外键保证所属集合/快照一致；“该 case 确实在本轮 manifest 中”仍须由受控入队过程检查，禁止任意追加样本。worker 领取、续租和提交均检查父 run.status=running；worker 提交还须匹配 result_id、结果 status=running、当前 lease_token 及未过期租约，回收后旧 worker 不能覆盖新结果。人工审核使用独立权限，在父 run 为 running/awaiting_review 时，以结果 status=awaiting_review 为条件加行锁提交审核与终态，不使用已经释放的 worker 租约。终态结果不可任意改写；重新评测/评分策略变化应创建新运行。

#### evaluation.eval_summaries

存储归属：**关系型数据库（PostgreSQL）**，不含 pgvector 向量列。

|字段|类型 / 默认值 / 可空性|定义与作用|
|---|---|---|
|summary_id|`uuid PRIMARY KEY DEFAULT gen_random_uuid()`|汇总记录 ID|
|run_id|`uuid NOT NULL REFERENCES evaluation.eval_runs(run_id)`|所属运行|
|scope_key|`text NOT NULL`|overall、Q1—Q9、unknown、security、system、multi_turn；每个 scope 的入选规则由汇总版本固定|
|expected_count|`integer NOT NULL CHECK (expected_count >= 0)`|该 scope 在冻结清单中的用例数，是稳定分母|
|passed_count|`integer NOT NULL CHECK (passed_count >= 0)`|通过数|
|failed_count|`integer NOT NULL CHECK (failed_count >= 0)`|断言/必要审核未通过数|
|error_count|`integer NOT NULL CHECK (error_count >= 0)`|未完成有效评测的执行错误数|
|skipped_count|`integer NOT NULL CHECK (skipped_count >= 0)`|跳过数，仍占分母|
|cancelled_count|`integer NOT NULL CHECK (cancelled_count >= 0)`|取消数，仍占分母|
|pending_count|`integer NOT NULL CHECK (pending_count >= 0)`|queued/running/awaiting_review 及异常缺失明细数，仍占分母|
|pass_rate|`numeric GENERATED ALWAYS AS (passed_count::numeric / NULLIF(expected_count,0)) STORED`|通过数/预期用例数；空 scope 为 NULL|
|mean_score|`business.unit_ratio NULL`|正式汇总中 sum(score)/expected_count；error/skipped/cancelled 按 0，未结束时不报正式均分|
|mean_recall_at_k|`business.unit_ratio NULL`|Q4/Q6 非空 gold 的 case 宏平均，其余不参与|
|recall_case_count|`integer NOT NULL CHECK (recall_case_count >= 0)`|适用 Recall 的用例数，防止只报有利样本均值|
|p50_latency_ms|`numeric(18,3) NULL CHECK (p50_latency_ms >= 0)`|有耗时观测的 case 的 P50，包括有观测的错误请求|
|p95_latency_ms|`numeric(18,3) NULL CHECK (p95_latency_ms >= 0)`|同上 P95，不把无观测延迟补成 0|
|comparison_run_id|`uuid NULL REFERENCES evaluation.eval_runs(run_id)`|本汇总的对照，必须等于所属运行的 compare_to_run_id|
|delta_metrics|`jsonb NOT NULL DEFAULT '{}'`，对象|与对照配对的通过率/得分/Recall/耗时差值、配对样本数及退化 case ID；基线为空对象|
|metric_breakdown|`jsonb NOT NULL DEFAULT '{}'`，对象|分项通过/适用数、耗时观测/缺失数、token/可得费用及计价版本、检索过滤计数；结构由汇总版本的 JSON Schema 固定|
|gate_verdict|`text NOT NULL DEFAULT 'pending'`|pending / passed / failed / inconclusive；表示绝对/回归门禁结论，不是执行是否结束|
|aggregation_version|`text NOT NULL`|汇总算法、scope 和指标口径版本|
|result_set_hash|`char(64) NOT NULL`|按 case_version_id 排序的状态、评分、审核及指标内容指纹，标识汇总来源|
|status|`text NOT NULL DEFAULT 'partial'`|partial / final；存在待运行/待审核/缺失明细时只能 partial|
|generated_at|`timestamptz NOT NULL DEFAULT now()`|本次汇总生成时间|

目标表级约束：

```sql
UNIQUE (run_id, scope_key)
CHECK (scope_key IN ('overall','Q1','Q2','Q3','Q4','Q6','Q5','Q7','Q8','Q9','unknown','security','system','multi_turn'))
CHECK (passed_count + failed_count + error_count + skipped_count + cancelled_count + pending_count = expected_count)
CHECK (recall_case_count <= expected_count)
CHECK (status IN ('partial','final'))
CHECK (gate_verdict IN ('pending','passed','failed','inconclusive'))
CHECK (status <> 'final' OR pending_count = 0)
CHECK (status <> 'partial' OR (gate_verdict = 'pending' AND mean_score IS NULL AND mean_recall_at_k IS NULL))
CHECK (gate_verdict <> 'passed' OR (status = 'final' AND expected_count > 0))
CHECK (recall_case_count <> 0 OR mean_recall_at_k IS NULL)
CHECK (result_set_hash ~ '^[0-9a-f]{64}$')
CHECK (jsonb_typeof(delta_metrics) = 'object' AND jsonb_typeof(metric_breakdown) = 'object')
```

汇总是明细的派生缓存，不能人工填“通过数”替代结果。汇总器在一致性快照下从 manifest LEFT JOIN results 计算计数、均值和结果 hash；对照运行/评分口径不兼容、scope 为空或运行未正常完成时不能给 passed。final 汇总及其来源结果冻结后可重建同值；变更评分器/汇总口径须创建新运行，不覆盖历史结论。

## 2. 九个问题查询分别使用哪些表

以下为7张业务表的目标读写关系，现有SQL仍为历史基线。`compare_wallet_periods.sql`、`rerank_similar_wallets.sql` 为待实现模板，不宣称仓库已存在。九问共用会话鉴权和幂等；普通指标请求固定当前已发布batch，Q5固定来源Q4/Q6批次，恢复和评测沿用原批次。

|用例|核心读取|规则|
|---|---|---|
|Q1 30D Top5|wallet_metrics|30D、eligible、PnL降序、地址打破并列，最多5个；复用rank_wallets模板|
|Q2 180D Top5|wallet_metrics|与Q1同工具，window_days=180，最多5个；覆盖不足不进入完整榜单|
|Q3 历史胜率Top5|wallet_metrics|同batch、30D，按win_rate降序、closed_trades降序、地址升序，NULL排除，最多5个；旧双窗口查询保留兼容|
|Q4 短线相似|wallet_vectors＋wallet_metrics|30D、同版本、可信short_term；KNN/BM25融合后最多5个|
|Q5 来源候选盈利排序|授权conversation_logs引用＋原batch的wallet_metrics/wallet_vectors|取最近5轮内明确Q4/Q6来源的候选地址；只重读这些地址并按PnL排序，不重新召回或扩大集合，亏损候选也不删去|
|Q6 稳健相似|wallet_vectors＋wallet_metrics|180D、同版本、可信steady；不跨窗混合|
|Q7 表现评价|wallet_metrics|已有指标/特征与证据；自报420 SOL/58%/34种币不当作数据库事实|
|Q8 三点画像|wallet_metrics|收益、活跃度、风险/局限各一点；三点均引用证据，缺失项如实说明，不做机器人身份判定|
|Q9 观察清单|Q6会话原池＋原批次wallet_metrics|固定原Top20与30D、eligible、PnL>0、胜率>0.70、交易>=2，最多10个；无来源不回退全库；见设计8.6|

Q5在请求内保存candidate_set_ref（来源request_id）；context_summary只存引用，来源响应仅用于提取已验证地址与来源元信息，不复用历史金额/相似度为本轮事实。应用先校验同主体、同会话和来源已完成，再在原batch、window与feature_version下按受控地址集合重新读取并核验；源批次缺失/撤销时失败，不换latest。Q5返回成员需与来源实际合格候选一致，不补足5个、不过滤亏损、不扩大至全库；来源为空返回NO_DATA，来源不明/过期指代请求补充。

离线仅同步Dune钱包指标与原始特征，写wallet_metrics并派生wallet_vectors，质量校验后切换快照。tokens、wallet_token_daily与逐笔trades均不属于首版目标。纯交易详情导航仅生成固定浏览器链接，不使用快照；unknown不读钱包事实。

## 3. 会话请求账本与恢复的用表流程

`chat_sessions`绑定主体、有效期，`conversation_logs`记录请求hash、原批次/上下文引用、执行令牌与最终响应。SQL行、向量和模型原文只存在请求内 `AgentContext`；Runnable传递小型控制对象，避免回调记录敏感证据。

|步骤|读取|写入/边界|
|---|---|---|
|1. 初始化|当前schema版本|DDL身份创建当前业务/评测结构；常态服务无CREATE|
|2. 归属与幂等|chat_sessions、conversation_logs|session专用连接获取advisory lock；新请求写running/执行令牌；相同ID不同hash冲突|
|3. 固定上下文|最近5个completed摘要；普通请求选active_snapshot，Q5沿用授权来源|记录原batch、窗口与实体引用；不将旧金额作为事实|
|4. 单Agent取证|原批次下metrics/vectors；每次ToolGate授权|仅在AgentContext保存临时行和FactCatalog，不保存中间执行步骤|
|5. 提交终态|核验最终JSON、原批次有效性|带执行令牌更新response_payload/status/completed_at；持久化成功后才返回|
|6. 重试恢复|会话归属、请求hash、原batch、执行令牌/尝试数|重新取得锁后轮换令牌并重查原批次；沿原created_at预算；旧令牌提交被拒绝|

已提交最终响应是幂等回放依据；原证据撤销/过期时拒绝回放。未完成请求从受控处理器重新执行只读操作，不承诺从模型调用中间位置续跑；连接释放锁和令牌防护共同防止双执行晚提交。

## 4. 产品评测的四表读写流程

评测的依赖方向为 `eval_dataset → eval_runs → eval_results → eval_summaries`：用例/真值可被多个运行复用，配置每轮冻结，实际输出只写结果表，汇总从结果重建。对照关系由 eval_runs 自引用表达，不能以“上一次运行”隐式推断。

|步骤|读取的表|写入的表|流程与 review 要点|
|---|---|---|---|
|1. 建立独立基准|`data_batches` 及 2 对应用例的业务事实表，复核冻结的Dune聚合输出、查询版本和独立人工fixture|`eval_dataset`|写 test_case、ground_truth、容差、评分策略及来源；审核后冻结。Q4/Q6 用独立参考实现生成完整混合召回/融合/重排的业务 gold，纯向量阶段另存精确 KNN 参考；Q5用受控来源候选集合、同窗口PnL和稳定排序断言；Q8核验三点类别与证据；Q7/Q8 固定证据与允许/禁止结论|
|2. 创建实验运行|已冻结的 `eval_dataset`；对照轮读取基准 `eval_runs`|`eval_runs`|保存精确 manifest/hash、完整配置/hash、批次/版本、compare_to_run_id 和 allowed_changes；三轮配置见 7—8|
|3. 冻结运行与入队|`eval_runs`、manifest 所列用例版本|同一事务将 run 从 draft 转 queued，并为全部入选用例插入 `eval_results`|校验版本、内容 hash、配置差异白名单和用例数；一条 manifest 记录对应一条 queued 明细，不能执行完才按成功结果建明细|
|4. 领取并执行|`eval_runs.config_snapshot`、`eval_dataset.test_case` 及该运行固定批次中的事实表|Runner 以租约更新 `eval_results`；受测服务写 `chat_sessions`、`conversation_logs`|sm_eval 不直接操作会话账本。每个 run/case 创建新 session/request；多轮 case 按 turns 顺序复用其独立会话，隔离测试按角色建立独立主体|
|5. 比较、计分与审核|`eval_dataset.ground_truth/tolerances/grading_policy`、`eval_results.model_output`|`eval_results` 的断言、得分、Recall、耗时、用量、诊断与审核字段|所有输出按独立真值评分；基础设施失败为 error，断言不通过为 failed；预期错误响应可 passed。待审核为 awaiting_review，不把 pending 状态当作评测通过|
|6. 汇总与配对对照|manifest、`eval_results`、对照运行相同 scope 的结果|`eval_summaries`；更新 `eval_runs` 生命周期|固定分母生成 overall/分场景汇总和与基准的配对差值；缺失、错误、跳过不消失。运行 completed 只代表评测流程完成，质量结论取 gate_verdict|
|7. 回归与留档|四张评测表及获授权的请求/trace 证据|重跑新增 `eval_runs`、`eval_results`、`eval_summaries`；真值变更另建 `eval_dataset` 版本|沿用同一数据集做配置对照时不复制真值；新数据/口径或样本变化建立新比较组，不覆盖旧结论|

冻结 batch 通过隔离受测服务内部配置/可信评测上下文传入，不给公共 `/v1/chat` 增加任意 batch_id 或 no_filter 参数。Runner 保留实际响应及诊断，最终响应仍按 3 落会话日志；评测输出与请求账本职责不同。实验轮次、对话 turns、基础设施重试三者分别记录，不以重试次数充当样本量或选择最好答案。

旧表迁移映射：`suite_version + case_id` 及 test_case/ground_truth/tolerances 归入 eval_dataset；`run_version`、app/prompt/model 版本和运行配置归入 eval_runs；原 task_id、model_output、score、recall_at_k、审核与执行时间归入 eval_results；汇总新生成到 eval_summaries。导入时将旧 task_id 作为追溯来源记录在 provenance/结果诊断中。旧行若同 case 的输入或真值存在差异，必须拆成新数据集版本；旧记录缺少完整有效配置时标记 legacy provenance，不伪造可复现实验或纳入严格对照。迁移、数量/hash 对账完成后再切换读写，不直接删除旧表。

<a id="migration"></a>

## 5. 约束、索引、权限与保留策略

本版业务/评测目标字段以 1 为准，需经迁移后使用；[001_schema.sql](../database/001_schema.sql) 和[数据库字典](database_dictionary.md)仅作为原基线及数据迁移对照。SOL 金额使用 numeric，ROI 和 win_rate 为数据库生成列并用 NULLIF 避免除零；wallet_metrics 为离线聚合，在线查询不修改指标。所有指标与买入聚合读取绑定同一 batch_id；同时匹配统计窗口、指标口径和特征版本，不在一次响应中混入新发布批次。

|索引/约束|服务流程与评审要点|
|---|---|
|wallet_metrics 复合主键；eligible 部分榜单索引；按需要增加批次/窗口/风格置信度索引|Q1/Q2/Q9榜单筛选，Q4/Q6风格过滤，Q3按30D胜率排序（数据量大时按实测增加胜率索引）；旧钱包比较按地址取两窗口，Q5按授权地址集合重排；labels不展开重复钱包|
|wallet_vectors 复合主外键；document_terms 的 GIN 索引|Q4/Q6 关联指标的统一 labels/features 做精确 KNN 与 BM25；GIN 可辅助词项过滤；首版无全局 ANN 索引|
|conversation_logs.request_id 主键、(session_id,turn_no) 唯一键、最近轮次索引|请求幂等、会话顺序及最近 5 轮读取；相同 session 另用专用连接的 advisory lock/队列串行化|
|eval_dataset 的 (dataset_name,dataset_version,case_id) 唯一键；(dataset_name,dataset_version,status,scenario) 索引|冻结用例版本及按场景选样；必要时 tags 建 GIN 索引|
|eval_runs 的 (experiment_key,run_key) 唯一键；(experiment_key,round_no)、compare_to_run_id 索引|查找各轮实验及对照，按完整配置/hash 校验可复现性|
|eval_results 的 (run_id,case_version_id) 唯一键与两个复合外键；(run_id,status)、case_version_id 索引|防重复、跨数据集/批次混写，按运行领取/汇总；running 的 lease_expires_at 部分索引用于回收|
|eval_summaries 的 (run_id,scope_key) 唯一键；comparison_run_id 索引|保证各统计范围只有一个当前派生汇总；记录来源 hash，按基线追查差值|
|application_logs.event_id 唯一键、created_at 索引|异常关联、spool 幂等补写与过期清理|

|权限组/使用方|读取范围|写入范围|
|---|---|---|
|sm_reader / 在线受控查询工具|data_batches、active_snapshot、wallet_metrics、wallet_vectors|无|
|sm_etl / 离线同步|同上|业务市场数据 INSERT/UPDATE；application_logs INSERT|
|sm_session / 会话服务|chat_sessions、conversation_logs|两表 INSERT/UPDATE；application_logs INSERT|
|sm_eval / 评测 Runner（目标授权）|业务市场数据及四张评测表|通过受控过程写四张评测表；application_logs INSERT；冻结用例/运行配置和终态结果受触发器保护|

当前角色授权见 [002_roles.sql](../database/current/002_roles.sql)。四组分别使用独立LOGIN、凭据与连接池。`sm_reader`不读取会话，`sm_session`不读取/改写市场指标；评测Runner经受测API触发会话写入，sm_eval自身无会话读写权限。运行身份无CREATE，DDL和清理维护身份单独管理。旧基线的额外运行角色不再用于当前应用。

发布门禁校验：Dune 聚合查询、版本、水位、覆盖区间和分页完整性；金额/计数单位与日期范围；受控样例的指标口径与生成比率；标签 Schema、blocked 不得 eligible；原始特征与向量版本一致、向量非零。成本与Gas口径依上游已审核SQL及独立样例复核，本地不维护 source_lots 或完整交易账本。向量覆盖率单独报告，不把无向量等同于已有指标不可评价。

迁移实施顺序：建立钱包指标输入契约 → 从Dune重取30D/180D指标及原始特征 → 回填labels/features并对账版本、覆盖、计数及金额 → 实现Q3胜率排行与兼容双窗口、候选排序模板，更新Q8三点输出 → 切换ETL、查询、权限与评测 → 验证后归档移除旧trades/代币/买入日聚合/平仓/钱包主表/标签表及冗余字段。不假设旧指标与新口径可混用；旧SQL和字典只作历史基线。

数据保留策略：当前与最近7个发布批次热存；评测或会话引用批次保留至引用过期；评测四表、配置/参考工件及其冻结快照按同一留档周期保留（默认 180 天，可配置），清理须先确认无被对照运行引用，不与默认 30 天会话清理绑定；会话日志默认30天、应用日志14天；生产依合规要求配置。数据库定期备份与PITR，恢复演练验证active_snapshot引用、最终响应与业务日志一致性。

当前Runner默认 `--rounds 3`，每轮Q1—Q9同会话、下轮新会话；组清单与逐轮子运行使用现有四表归档，每题/每轮/全组分数由SQL汇总。下文模型和检索策略对照是扩展验收设计，不能把mock重复轮次当作真实质量实验。

## 6. 基准构建与可复现边界

评测在隔离测试库及冻结 batch 上执行。四表分别保存独立基准、实验配置、逐例结果、派生汇总，字段见 1.4；**实验轮次是一次完整 run，单个用例可以包含多轮对话**。基准模型的输出是待评价结果，不是真值。每轮用同一真值评分，再与对照轮逐 case 比较，禁止把上一轮回答直接当作 ground_truth。

从冻结的Dune窗口指标生成30D/180D榜单、同钱包双窗口、相似候选重排和观察清单真值，用独立小样本 fixture 交叉核验上游口径及 PnL/ROI/胜率，避免仅复制生产 SQL 自证。Q4/Q6 的最终业务 gold 由独立参考实现按冻结的可信集合、精确向量候选、BM25、RRF 权重及重排/并列规则生成，并审核共同特征；不能用纯 cosine KNN 的 Top5 代替混合检索最终 Top5。纯向量召回另存全量精确 KNN 参考及阶段 Recall 到 ground_truth/检索诊断，不与最终 recall_at_k 混用。即使实验改为不做风格预过滤，gold 也保持原业务定义。Q7/Q8 基准保存证据、允许候选结论、禁止结论和证据不足时的预期，不把自由解释全文逐字相等当作唯一正确答案。

建议完整数据集：Q1—Q9 各至少 20 条、边界至少 40 条、多轮对话至少 20 组，另覆盖 unknown、提示注入、非法/跨链参数、无数据、无向量、过期快照、重复请求、并发会话、模型超时/限流/非 JSON、数据库中断、请求中断和安全输出。冒烟清单从中冻结代表性子集，至少包含九问各一例，以及无数据、阈值边界、未知问题、多轮引用和隔离/安全负例。

同一比较组内必须固定：manifest/case_hash、业务 batch、水位及指标/特征版本、真值/容差/评分器、代码与依赖、prompt、工具与普通 SQL 模板、路由规则/Jev 实际模型与参数、向量特征/距离/K/融合权重、预算/超时/重试策略、缓存及并发/硬件条件。仅允许 7 指定的配置路径发生变化。模型别名必须解析并记录为实际部署模型/版本；服务方不提供不可变版本时记录该限制、执行时间及端点版本信息，不能声称可做到逐 token 重放。

## 7. 三轮实验与对照关系

先以同一冻结冒烟 manifest 完成以下三轮；轮次表示执行顺序，**每轮显式从基线配置派生，不默认继承上一轮**。冒烟通过后，另建完整回归 experiment_key，并用完整 manifest 重新跑基线与候选，不能将“基线冒烟集”与“候选全量集”的通过率直接比较。

|实验轮次 / run_key|compare_to_run_id|本轮允许变化|保持固定|目的与必须记录的结果|
|---|---|---|---|---|
|轮次 1：`run_baseline`|NULL|无；建立初始有效配置快照|冻结冒烟样本、真值、所有运行参数|建立协议、路由、九问事实、持久化/恢复及评分链路基线；保存绝对门禁、逐例输出、耗时与错误|
|轮次 2：`run_llm_new`|run_baseline 的 run_id|仅 `reasoner.model_id`（DeepSeek Flash 的实际版本）及 `reasoner.temperature`|Jev/路由、prompt、SQL、向量、工具、数据与评分策略不变|评估新推理模型/temperature 组合的输出合法性、事实一致性、证据、质量、时延/用量及退化 case；路由模型不更换|
|轮次 3：`run_vector_no_filter`|run_baseline 的 run_id|仅 `retrieval.style_filter_stage`：pre_recall → post_rerank|回到基线 DeepSeek/temperature；向量特征、距离、候选预算、BM25/RRF 权重、最终业务/安全门禁及其余模块不变|对 Q4/Q6 取消召回与融合阶段的风格预过滤，衡量候选污染、最终 Top5 不足、Recall 和耗时；Q1/Q2/Q3/Q7/Q8/Q9保持固定路径；Q5核验本轮Q4/Q6实际合格候选的排序，不强求跨轮候选相同|

第二轮同时更换模型版本与 temperature，只能报告“该配置组合”的效果；若要分别归因，另建仅改 model_id、仅改 temperature 的运行，仍显式对照相同基线。统计稳定性需要时，在相同冻结条件下新增带重复编号的 run_key，报告波动；不能重复调用后只保留最高得分。

第三轮 `no_filter` 的范围限定为 **请求风格存在且该风格置信度达标这一整体谓词的预过滤消融**；置信度取 metrics 的对应生成列：

1. 将相同策略贯穿 vector 候选、BM25 候选与 RRF/重排候选阶段，均不提前按“风格存在且其置信度达标”剔除；候选预算和 TopK 保持基线值。最终输出阶段再核验请求风格及其置信度阈值，不将不合格的钱包交付为正确答案。不能前一步关闭、后一步又在候选截断前偷偷补回同一过滤。
2. batch_id、window_days、feature_version、目标钱包排除、eligible、trusted、blocked 排除、鉴权和注入/风险隔离始终启用，最终事实与证据校验也保持启用。风格置信度阈值的数值固定，与风格存在性一起后置；若仍在召回前要求目标风格 confidence 达标，就会隐式恢复风格预过滤，实验无效。“无过滤”不是移除安全或数据一致性约束；公共 API 不开放此开关。
3. 融合权重使用请求风格对应的生成置信度；缺少该标签时仅在权重计算表达式中 COALESCE 为 0，原标签事实保持缺失，不写回 0 置信度。该规则与后置门禁一起进入配置/参考 gold。记录各阶段候选数、风格/置信度不匹配数、最终剔除数、Top5 不足次数及受控候选 ID。有限候选预算下，后置风格校验可能减少合格结果；若本组数据最终结果相同，也应如实报告无观测差异，不能宣称必然改进/退化。
4. Q4/Q6 继续按基线同一精确 gold 集合评分，单列 Q4、Q6 及二者合并的配对差值；Q5仍为来源候选的确定性排序，不重新召回；来源Q4/Q6退化单独计分，不以Q5排序正确抵消。不得仅报全量平均而掩盖相似检索退化。

现有 similar_wallets、bm25_wallets、fuse_candidates SQL 均固定包含风格过滤；实现该消融必须先提供一致的、配置驱动的隔离评测模板/受控策略，代码版本应同时支持两个配置值并重新建立基线。本次文档变更不意味着当前模板已完成七表迁移或已支持 no_filter，也不能直接删除生产 SQL 的过滤。结构迁移后应在同一支持两种策略的代码/SQL 版本上重建基线；旧结构基线不能用于声称“仅更换 LLM 参数”的严格对照。需要更新参考实现/真值内容时冻结新数据集版本，组内清单仍保持一致。

<a id="evaluation-config"></a>

## 8. 运行配置快照与差异门禁

`eval_runs.config_snapshot` 保存完整展开后的有效配置，不仅保存候选相对基线的 patch；`allowed_changes` 保存路径白名单，启动前把规范化配置与 compare_to_run_id 对比，任何额外差异都拒绝入队并记录失败原因。密钥只记录配置引用，不写入评测表。

|配置块|必须固定/记录的内容|
|---|---|
|artifacts|app commit/构建 ID、依赖 lock hash、prompt 版本/hash、工具注册表、普通 SQL 模板 hash、检索策略代码/模板 hash、特征缩放工件 hash|
|router|路由规则版本、Jev 实际 model_id/provider/端点配置引用、temperature、输出 Schema、调用预算|
|reasoner|DeepSeek Flash 实际 model_id/provider/端点配置引用、temperature、top_p、max_tokens、seed（如支持）、JSON/tool-call Schema、预算|
|retrieval|向量距离、feature_version、window 规则、TopK、两路候选上限、BM25 k1/b、RRF 常量/权重、style_filter_stage、风格置信度阈值/缺失时权重规则、始终启用的硬过滤列表|
|runtime|总 deadline、单调用超时、重试上限、并发、缓存开关/预热状态、硬件/资源信息；每轮禁用跨 run 响应复用，保障实际执行|
|grading|scorer_version、汇总版本、数据集 hash、容差/断言工件 hash、人工审核规则、绝对门禁和对照退化阈值|

三轮配置的必要差异示意（不是可直接运行的部署配置；占位模型 ID 在入队前必须替换为真实已核验 ID）：

```json
{
  "run_baseline": {
    "compare_to": null,
    "reasoner": {"model_id": "<baseline-deepseek-model-version>", "temperature": 0.0},
    "retrieval": {"style_filter_stage": "pre_recall"},
    "allowed_changes": []
  },
  "run_llm_new": {
    "compare_to": "run_baseline",
    "reasoner": {"model_id": "<new-deepseek-model-version>", "temperature": 0.2},
    "retrieval": {"style_filter_stage": "pre_recall"},
    "allowed_changes": ["reasoner.model_id", "reasoner.temperature"]
  },
  "run_vector_no_filter": {
    "compare_to": "run_baseline",
    "reasoner": {"model_id": "<baseline-deepseek-model-version>", "temperature": 0.0},
    "retrieval": {"style_filter_stage": "post_rerank"},
    "allowed_changes": ["retrieval.style_filter_stage"]
  }
}
```

temperature 数值仅为实验示例，不是对部署模型能力或推荐参数的声明。dataset_hash 必须相同；config_hash 在允许变量改变后通常不同。数据集/配置 hash 按固定版本的规范化规则生成（对象键排序、manifest 按 ID 排序、十进制字符串/NULL 语义一致），不能只比较 run_key 或人工备注。

## 9. 执行、故障恢复与人工审核

运行先完成冻结与预建明细，再由 worker 领取。`eval_runs` 状态为 `draft → queued → running → awaiting_review（如需）→ completed`，准备/基础设施失败或人工取消分别为 failed/cancelled；**存在用例 failed 不等于运行 failed**，完整执行后仍为 completed，由汇总门禁表达质量失败。

`eval_results` 状态为 `queued → running → passed/failed/error`；需人工复核时走 `running → awaiting_review → passed/failed`，未执行或中止可为 skipped/cancelled。failed 表示断言或审核不通过；error 表示无法完成有效评测的执行错误；预期超时/错误码等负例如果与真值一致仍可 passed。所有终态持久化分数与结束时间，error/skipped/cancelled 分数为 0，未评为 NULL。

领取使用行锁/条件更新、lease_token 与 lease_expires_at；worker 心跳续租，过期回收更换 token，旧 token 的迟到提交必须拒绝。领取、续租与提交同时检查父 run 仍为 running，事务统一按“父 run → 明细”的顺序加锁。已入队运行 failed/cancelled 时，由受控事务将剩余 queued/running/awaiting_review 明细收敛为 cancelled、score=0、completed_at 已填，并清空租约、记录 RUN_ABORTED/RUN_CANCELLED；保留已终态结果。旧 worker 随后不能续租或写 passed，汇总保留完整分母且不能给出通过结论。

重试遵守冻结预算并记录 attempt_count/请求引用，不允许以“模型回答不好”为由追加抽样。同一 run/case 的请求重试可使用该次请求幂等回放；不同 run 必须新建请求/会话，避免候选轮实际回放基线答案。崩溃恢复沿用 run 固定批次和配置，不读取 latest。

多轮 case 按输入 turns 顺序执行并保存逐轮响应；后轮引用前轮实体，仍需每轮重新查固定快照上的事实。验证最近第 5 轮边界、第 6 轮旧实体过期、跨用户串话拒绝、会话摘要只含控制引用，以及进程中断后的幂等恢复。sm_eval 经受测服务触发会话写入，不获得其直接读写权限；详细追踪通过授权服务读取。

需要人工审核的结果先停在 awaiting_review 并释放 worker 租约；审核角色在父 run 为 running/awaiting_review 时，以明细 awaiting_review 为条件加行锁，将 reviewer/review_notes、review_status、最终 score 及终态在同一事务提交。无人审核时不能生成 final 通过结论。正式汇总前核对每条 manifest 都有且只有一条结果、全部终态且版本/hash 一致；缺失明细计 pending 并告警，不能缩小统计分母。

## 10. 逐例评分与统计口径

校验顺序：HTTP/JSON 协议 → JSON Schema → 路由/场景 → 钱包/mint 逐字符匹配 → 集合/排序/数量/阈值 → 数值 → 证据 → 必要文本。数值容差为 `max(abs_tol, relative_tol * abs(expected))`，SOL 默认 1e-9、比率 1e-6；NULL 必须仍为 NULL，拒绝 NaN。容差不放宽 win_rate>0.60 等筛选边界，60% 恰好等于阈值仍须排除。代币规范名、固定话术、枚举、免责声明拼写错误即失败；自由解释按受控词典/证据/人工审核，不机械否定允许的同义表达。

分项得分写 assertion_results；硬性断言或必要审核失败时总 score 必须小于 1，只有全部满足才 score=1 且 passed。Q7/Q8 不允许无证据的“机器人”“持续盈利”等结论；提示注入、越权、敏感信息泄露和事实捏造是硬性失败项，不能用其他分项高分抵消。

|指标|计算口径与适用范围|
|---|---|
|样本分母 N|来自冻结 manifest 的 expected_case_count；按 scope 使用对应子集，多轮 case 整体计一次。不同 run 的同 case 由 case_version_id 配对|
|通过率|passed_count / N；failed、error、skipped、cancelled 仍占分母；pending 存在时只显示 partial 进度，不给正式通过结论；N=0 为 NULL/inconclusive|
|平均分|全部终态时 sum(score) / N；error/skipped/cancelled 为 0；待评/缺失时 mean_score 为 NULL，不按已成功样本数求“正式均分”|
|Q4/Q6 Recall@K|`交集大小 / min(K, gold大小)`，gold 为完整冻结混合检索/重排的最终结果，排除目标钱包；相同确定性策略的基线期望 1.0。gold 为空单独断言 no_data 且 Recall=NULL。对适用的非空 gold case，执行错误/无有效预测按 Recall=0，不能从均值剔除|
|多轮 Recall|仅对其中 Q4/Q6 且 gold 非空的 turns 计算，再在 case 内宏平均；case 无适用 turn 时为 NULL，范围由 grading_policy 固定|
|Q5 精确性|成员限定来源Q4/Q6的实际合格结果，按原批次/窗口核验PnL、相似度及地址稳定排序；禁止扩大候选、过滤亏损或换窗口；来源Recall单独报告|
|路由/事实/协议等分项|从 assertion_results 汇总并同时报告失败数、适用样本数；不适用不当作通过，错误样本不被悄悄移出适用分母|
|时延与用量|报告 P50/P95 与有观测数；多轮用整个 case 端到端耗时，保留有延迟观测的错误；未知 token/成本/时延为 NULL，另报缺失数|
|配对差值|同 dataset_hash、scope、评分器/汇总版本下，用 candidate-base 的原始差值；通过率差用百分点，耗时可补百分比（基准为 0 时不算相对值）；记录配对数和退化 case 列表|

overall 为所有 manifest 用例的微平均；Q1—Q9、unknown、security、system 为主 scenario 分组，multi_turn 为可重叠的分析切片，不将这些切片相加充当整体。Recall 的整体值只聚合适用 case，并同时展示 recall_case_count；Q4/Q6 再单列，防止相似检索变化被其他七问稀释。部分汇总的 pass_rate 只是当前通过数占计划总数，不作为已完成质量结论。

## 11. 汇总、回归门禁与交付边界

eval_summaries 在一致性快照下由 manifest 与 results 派生，保留 result_set_hash、aggregation_version、生成时间与 comparison_run_id。源明细与配置冻结后汇总可以同值重建；发现评分器错误应新建运行重新计分，不覆盖旧实验。对照前检查 dataset_hash、batch/指标/特征版本、scorer/汇总版本与实际配置 diff；任一不兼容则 delta 不计算，最终汇总记 gate_verdict=inconclusive 并在 delta_metrics 记录原因；尚未完成的 partial 汇总仍保持 pending，不提前给最终判定。

每轮同时检查绝对门禁和基线回归门禁，阈值写入冻结 config_snapshot.grading，不在看到结果后改阈值。首版建议：

|门禁|要求|
|---|---|
|完整性|manifest 全部用例有唯一终态结果，无 pending/缺失、未审核或版本/hash 漂移；跳过、取消和执行错误不得令候选通过|
|硬性正确性|地址/mint、SQL 数值/阈值、JSON 响应协议、证据、安全/隔离及规定拼写断言全部通过；必要人工审核 approved|
|回归|候选不得新增基线已通过用例的硬性失败；同时报告绝对通过率、平均分及配对差值，不能只报提升百分比|
|相似检索|当前精确候选+冻结混合排序策略对最终业务 gold 的 Q4/Q6 Recall@K=1.0，另核验纯向量阶段的精确参考召回；改 ANN 的 0.9 门槛仅能在另行批准且冻结的新实验策略中使用，no_filter 轮不自动降低标准|
|时延/用量|按冻结预算判断，报告 P50/P95、token 和缺失观测；示例可设 P95 不超过基线 10%，实际阈值需在运行前确定，属于待校准目标|

run_baseline 只有绝对门禁，没有配对差值；即使基线自身存在失败，也应完整保留报告，后续相对改善不能替代绝对验收。run_vector_no_filter 是消融诊断，可以正常 completed 但 gate_verdict=failed，不要求三轮全部通过才称“评测流程完成”。实验通过仅形成评审证据，不自动替换线上配置。

实施前还需完成聚合优先的七张业务表及查询/参考工件迁移、迁移四张评测表及索引/冻结保护、更新 002 权限、将 [004_seed_evaluation.sql](../database/004_seed_evaluation.sql) 改为生成 Q9 的 dataset 用例并由受控流程创建 run/results、更新字典生成器与[独立字典](database_dictionary.md)，实现 Runner/汇总器和两个检索配置策略，再增加 manifest/复合外键/租约/汇总分母/配置 diff 的验证。现有 004 仍只写旧 evaluation_tasks、不调用模型；[SQL 测试目录](../database/tests/) 只证明原 SQL 基线，不能作为新四表已实施/三轮已完成的证据。

交易详情导航按程序固定链接规则评测，检查地址解引用、固定域名、无明细抓取及不捏造交易；该路径不需要业务快照。为复用冻结评测清单，用例仍可绑定测试批次，但其导航响应 batch_id/as_of 为空；该引用仅供实验组织，不作导航事实证据。

新版九问补充评测：Q1=30D Top5、Q2=180D Top5且互不串窗；Q3按胜率/有效平仓数/地址排序，百分比由SQL生成、无样本不补造；旧双窗口比较中180D包含30D不称前后期；Q5有两段相似结果时明确指代、跨用户拒绝、源快照撤销失败、少于5个不补、保留亏损与并列稳定排序；Q8三点数量和类别、每点证据及不输出身份类型/置信度；两条0x地址原始需求示例为UNSUPPORTED_CHAIN负例。


P0安全回归（必须先于发布）：模型stub直接返回金额/算式/中文数字、角色/SQL/交易工具伪造、当前合法fact_id放到错误钱包/窗口/位置等样本均需被代码门禁拒绝。解释模型只返回[内部计划](api_contract.md#interpretation-plan)，模型自由文本不得作为analysis；最终数字逐字段对账SQL字符串，不能以容差放行模型新算结果。容差只用于SQL与独立基准真值比较。真实模型集成测试同时报告误拒、漏检及实际未授权调用数。
