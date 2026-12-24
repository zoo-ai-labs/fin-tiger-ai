# 数据库完整字段字典（历史SQL基线）

**历史归档，非当前安装说明。** 本文件由旧版 `database/001_schema.sql` 生成；当前LangChain Core单Agent应用以 `database/current/001_schema.sql` 为准，仅使用七张业务表、四张评测表与public运维表，不使用下文旧框架状态结构。

此文件由 `database/generate_dictionary.py` 根据001_schema.sql生成业务/评测字段定义。类型、默认值、非空、生成表达式均保留；表级复合主键/外键/CHECK见每表后的约束及[建表脚本](../database/001_schema.sql)。所有时间字段timestamptz，连接统一SET TIME ZONE UTC；金额JSON序列化为十进制字符串。

## 通用类型

- business.solana_address：varchar(44)，base58字符集及长度32..44；应用补充解码32字节检查。
- business.finite_amount：numeric(38,12)，拒绝NaN/Infinity；具体非负约束按字段定义。
- business.unit_ratio：numeric(12,9)，范围[0,1]。
- vector(16)：pgvector固定16维；维度变更需新特征版本及迁移，不直接混用。
- JSONB只做基本对象/数组CHECK；完整JSON内容由应用JSON Schema和ETL发布门禁验证。

## business.data_batches
|字段|完整列定义（含类型、默认值与约束）|含义|
|---|---|---|
|batch_id|`uuid PRIMARY KEY DEFAULT gen_random_uuid()`|不可变快照批次标识|
|source|`text NOT NULL DEFAULT 'dune' CHECK (source = 'dune')`|首版唯一链上来源|
|chain|`text NOT NULL DEFAULT 'solana' CHECK (chain = 'solana')`|单链限制|
|as_of|`timestamptz NOT NULL`|两个窗口的统一右开边界|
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
CHECK ((status = 'published') = (published_at IS NOT NULL))
```

## business.active_snapshot
|字段|完整列定义（含类型、默认值与约束）|含义|
|---|---|---|
|singleton|`boolean PRIMARY KEY DEFAULT true CHECK (singleton)`|全库唯一当前指针|
|batch_id|`uuid NOT NULL REFERENCES business.data_batches(batch_id)`|已发布批次，发布服务校验状态|
|updated_at|`timestamptz NOT NULL DEFAULT now()`|原子切换时间|

## business.wallets
|字段|完整列定义（含类型、默认值与约束）|含义|
|---|---|---|
|wallet_address|`business.solana_address PRIMARY KEY`|钱包地址，区分大小写|
|first_seen_at|`timestamptz NOT NULL`|Dune 首次观察时间|
|ingested_at|`timestamptz NOT NULL DEFAULT now()`|首次入库时间|

## business.tokens
|字段|完整列定义（含类型、默认值与约束）|含义|
|---|---|---|
|batch_id|`uuid NOT NULL REFERENCES business.data_batches(batch_id)`|快照外键|
|token_address|`business.solana_address NOT NULL`|mint 地址为身份，不以 symbol 为键|
|symbol|`varchar(64)`|去控制字符后的代币符号|
|name|`varchar(256)`|展示名称，不可信文本|
|decimals|`smallint NOT NULL CHECK (decimals BETWEEN 0 AND 30)`|精度|
|risk_status|`text NOT NULL CHECK (risk_status IN ('clear','suspected','blocked','unknown'))`|Dune 证据支持的风险状态|
|source_updated_at|`timestamptz NOT NULL`|来源更新时间|
|ingested_at|`timestamptz NOT NULL DEFAULT now()`|入库时间|

表级约束：
```sql
PRIMARY KEY (batch_id, token_address)
```

## business.wallet_labels
|字段|完整列定义（含类型、默认值与约束）|含义|
|---|---|---|
|batch_id|`uuid NOT NULL REFERENCES business.data_batches(batch_id)`|标签快照|
|wallet_address|`business.solana_address NOT NULL REFERENCES business.wallets(wallet_address)`|钱包|
|label|`text NOT NULL CHECK (label IN ('short_term','steady','ordinary','suspected_bot','blocked','unknown'))`|受控标签|
|window_days|`smallint NOT NULL CHECK (window_days IN (30,180))`|标签所属独立窗口|
|confidence|`business.unit_ratio NOT NULL`|标签置信度，不是收益预测概率|
|evidence|`jsonb NOT NULL CHECK (jsonb_typeof(evidence) = 'array')`|Dune 查询/规则证据|
|label_version|`text NOT NULL`|标签规则版本|
|source_updated_at|`timestamptz NOT NULL`|证据时间|

表级约束：
```sql
PRIMARY KEY (batch_id, wallet_address, label, window_days)
```

## business.trades
|字段|完整列定义（含类型、默认值与约束）|含义|
|---|---|---|
|batch_id|`uuid NOT NULL REFERENCES business.data_batches(batch_id)`|快照范围|
|trade_id|`text NOT NULL`|签名+外层/内层指令+规范化腿，稳定事件键|
|tx_signature|`varchar(100) NOT NULL`|原链上签名|
|instruction_index|`integer NOT NULL CHECK (instruction_index >= 0)`|路由规范化后序号|
|wallet_address|`business.solana_address NOT NULL REFERENCES business.wallets(wallet_address)`|交易钱包|
|token_address|`business.solana_address NOT NULL`|买卖目标 mint|
|side|`text NOT NULL CHECK (side IN ('buy','sell'))`|路由折叠后的买卖方向|
|block_time|`timestamptz NOT NULL`|确认交易时间 UTC|
|quantity|`numeric(60,18) NOT NULL CHECK (quantity > 0 AND quantity <> 'NaN'::numeric)`|目标代币数量|
|value_sol|`business.finite_amount NOT NULL CHECK (value_sol >= 0)`|成交时 SOL 计价金额|
|allocated_gas_sol|`business.finite_amount NOT NULL CHECK (allocated_gas_sol >= 0)`|全交易 Gas 按腿守恒分摊|
|quality_status|`text NOT NULL CHECK (quality_status IN ('valid','quarantined'))`|隔离行不参与统计|
|quality_reasons|`text[] NOT NULL DEFAULT '{}'`|缺价/垃圾/成本缺失原因|
|source_execution_id|`text NOT NULL`|Dune 执行溯源|
|ingested_at|`timestamptz NOT NULL DEFAULT now()`|入库时间|

表级约束：
```sql
PRIMARY KEY (batch_id, trade_id)
FOREIGN KEY (batch_id, token_address) REFERENCES business.tokens(batch_id, token_address)
```

## business.realized_closures
|字段|完整列定义（含类型、默认值与约束）|含义|
|---|---|---|
|batch_id|`uuid NOT NULL`|已匹配成本的快照|
|sell_trade_id|`text NOT NULL`|每个有效卖出事件聚合所有 FIFO 批次，仅计一次平仓|
|cost_basis_sol|`business.finite_amount NOT NULL CHECK (cost_basis_sol >= 0)`|被卖出部分历史买入本金|
|proceeds_sol|`business.finite_amount NOT NULL CHECK (proceeds_sol >= 0)`|已出售部分收入|
|gas_sol|`business.finite_amount NOT NULL CHECK (gas_sol >= 0)`|匹配买入 Gas 加卖出 Gas，分摊不得重复|
|realized_pnl_sol|`numeric(38,12) GENERATED ALWAYS AS (proceeds_sol - cost_basis_sol - gas_sol) STORED`|SQL 计算净已实现 PnL|
|holding_seconds|`numeric(24,6) NOT NULL CHECK (holding_seconds >= 0 AND holding_seconds <> 'NaN'::numeric)`|按售出数量加权持有秒数|
|source_lots|`jsonb NOT NULL CHECK (jsonb_typeof(source_lots) = 'array')`|FIFO 成本批次审计|

表级约束：
```sql
PRIMARY KEY (batch_id, sell_trade_id)
FOREIGN KEY (batch_id, sell_trade_id) REFERENCES business.trades(batch_id, trade_id)
```

## business.wallet_metrics
|字段|完整列定义（含类型、默认值与约束）|含义|
|---|---|---|
|batch_id|`uuid NOT NULL REFERENCES business.data_batches(batch_id)`|原子发布快照|
|wallet_address|`business.solana_address NOT NULL REFERENCES business.wallets(wallet_address)`|钱包|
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
|eligible|`boolean NOT NULL DEFAULT false`|成本/价格/质量达到展示准入|
|exclusion_reasons|`text[] NOT NULL DEFAULT '{}'`|不准入原因|
|computed_at|`timestamptz NOT NULL DEFAULT now()`|计算时间|

表级约束：
```sql
PRIMARY KEY (batch_id, wallet_address, window_days)
CHECK (winning_closes + losing_closes + breakeven_closes <= trade_count)
CHECK (token_count <= trade_count)
```

## business.wallet_vectors
|字段|完整列定义（含类型、默认值与约束）|含义|
|---|---|---|
|batch_id|`uuid NOT NULL`|必须与指标同一批次|
|wallet_address|`business.solana_address NOT NULL`|钱包|
|window_days|`smallint NOT NULL`|特征统计窗口|
|feature_version|`text NOT NULL`|离线标准化工件版本|
|behavior_vector|`vector(16) NOT NULL CHECK (vector_norm(behavior_vector) > 0)`|固定 16 维行为向量，非在线文本 embedding|
|features|`jsonb NOT NULL CHECK (jsonb_typeof(features) = 'object')`|16 维原始特征和缺失标记|
|document_terms|`text[] NOT NULL`|离线分词/受控词项，供真正 BM25|
|document_text|`text NOT NULL`|程序模板生成特征证据，不含自由提示词|
|label_confidence|`business.unit_ratio NOT NULL`|召回权重使用|
|trusted|`boolean NOT NULL DEFAULT false`|通过来源与注入过滤|
|created_at|`timestamptz NOT NULL DEFAULT now()`|离线生成时间|

表级约束：
```sql
PRIMARY KEY (batch_id, wallet_address, window_days)
FOREIGN KEY (batch_id, wallet_address, window_days) REFERENCES business.wallet_metrics(batch_id, wallet_address, window_days)
```

## business.chat_sessions
|字段|完整列定义（含类型、默认值与约束）|含义|
|---|---|---|
|session_id|`uuid PRIMARY KEY`|FastGPT session_id，也是 thread_id|
|principal_id|`text NOT NULL`|API key 映射主体，由服务端赋值|
|created_at|`timestamptz NOT NULL DEFAULT now()`|创建时间|
|expires_at|`timestamptz NOT NULL`|会话保留截止|

表级约束：
```sql
CHECK (expires_at > created_at)
```

## business.conversation_logs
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
|response_payload|`jsonb`|经校验最终输出/原始结构化降级数据，绝不回灌 State|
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

## business.application_logs
|字段|完整列定义（含类型、默认值与约束）|含义|
|---|---|---|
|log_id|`bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY`|日志键|
|event_id|`uuid NOT NULL UNIQUE DEFAULT gen_random_uuid()`|文件spool补写幂等事件键|
|request_id|`uuid`|可选请求关联；故障时允许无主记录|
|level|`text NOT NULL CHECK (level IN ('DEBUG','INFO','WARNING','ERROR'))`|分级日志|
|event_name|`text NOT NULL`|稳定事件枚举命名|
|safe_details|`jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(safe_details) = 'object')`|脱敏信息，无密钥/完整提示词|
|created_at|`timestamptz NOT NULL DEFAULT now()`|时间|

## evaluation.evaluation_tasks
|字段|完整列定义（含类型、默认值与约束）|含义|
|---|---|---|
|task_id|`uuid PRIMARY KEY DEFAULT gen_random_uuid()`|一次用例执行|
|suite_version|`text NOT NULL`|真值数据集版本|
|case_id|`text NOT NULL`|逻辑用例编号|
|run_version|`text NOT NULL`|回归运行版本，重跑新增行|
|app_version|`text NOT NULL`|应用版本|
|prompt_version|`text NOT NULL`|提示词版本|
|model_versions|`jsonb NOT NULL CHECK (jsonb_typeof(model_versions) = 'object')`|路由和推理实际模型ID|
|metric_version|`text NOT NULL`|口径版本|
|feature_version|`text NOT NULL`|向量版本|
|batch_id|`uuid NOT NULL REFERENCES business.data_batches(batch_id)`|真值冻结快照|
|test_case|`jsonb NOT NULL CHECK (jsonb_typeof(test_case) = 'object')`|turns请求列表/场景/断言|
|ground_truth|`jsonb NOT NULL CHECK (jsonb_typeof(ground_truth) = 'object')`|SQL基准结果/正确实体/指标|
|model_output|`jsonb`|每轮实际结构化输出|
|tolerances|`jsonb NOT NULL DEFAULT '{"sol_abs":"0.000000001","ratio_abs":"0.000001","relative":"0.000001"}'`|数值容差，不用于钱包/拼写|
|score|`business.unit_ratio`|总分0..1|
|recall_at_k|`business.unit_ratio`|相似查询召回率|
|review_status|`text NOT NULL DEFAULT 'not_required' CHECK (review_status IN ('not_required','pending','approved','rejected'))`|人工审核|
|reviewer|`text`|审核人|
|review_notes|`text`|审核理由|
|status|`text NOT NULL DEFAULT 'not_run' CHECK (status IN ('not_run','running','passed','failed'))`|未执行/运行中/通过/失败|
|error_code|`text`|失败分类|
|created_at|`timestamptz NOT NULL DEFAULT now()`|生成时间|
|started_at|`timestamptz`|执行开始|
|completed_at|`timestamptz`|执行结束|

表级约束：
```sql
UNIQUE (suite_version, case_id, run_version)
CHECK (status <> 'passed' OR (score = 1 AND review_status IN ('not_required','approved')))
CHECK (status NOT IN ('passed','failed') OR (score IS NOT NULL AND completed_at IS NOT NULL))
CHECK (status <> 'running' OR started_at IS NOT NULL)
```

## agent_checkpoint 自动表：逻辑字段说明

以下按已核验的Postgres Saver迁移结构记录，仅为理解与隔离设计；**不提供手工建表SQL**。部署锁定checkpoint-postgres版本后，由`await saver.setup()`创建，升级时复核实际结构。[上游迁移源码](https://github.com/langchain-ai/langgraph/blob/main/libs/checkpoint-postgres/langgraph/checkpoint/postgres/base.py)。四表无业务外键；应用不能直接写入它们。

### agent_checkpoint.checkpoint_migrations

|字段|类型/约束|用途|
|---|---|---|
|v|integer PK|框架内部迁移序号|

### agent_checkpoint.checkpoints

|字段|类型/约束|用途|
|---|---|---|
|thread_id|text NOT NULL，复合PK|前端session_id字符串|
|checkpoint_ns|text NOT NULL DEFAULT ''，复合PK|图命名空间|
|checkpoint_id|text NOT NULL，复合PK|检查点标识|
|parent_checkpoint_id|text NULL|上一检查点逻辑引用|
|type|text NULL|序列化类型|
|checkpoint|jsonb NOT NULL|控制State快照和框架元数据|
|metadata|jsonb NOT NULL DEFAULT '{}'|框架步骤信息；不塞入业务明细|

### agent_checkpoint.checkpoint_blobs

|字段|类型/约束|用途|
|---|---|---|
|thread_id|text NOT NULL，复合PK|会话|
|checkpoint_ns|text NOT NULL DEFAULT ''，复合PK|命名空间|
|channel|text NOT NULL，复合PK|状态通道|
|version|text NOT NULL，复合PK|通道版本|
|type|text NOT NULL|序列化类型|
|blob|bytea NULL|序列化控制字段内容；不是业务缓存|

### agent_checkpoint.checkpoint_writes

|字段|类型/约束|用途|
|---|---|---|
|thread_id|text NOT NULL，复合PK|会话|
|checkpoint_ns|text NOT NULL DEFAULT ''，复合PK|命名空间|
|checkpoint_id|text NOT NULL，复合PK|对应检查点|
|task_id|text NOT NULL，复合PK|框架节点任务|
|idx|integer NOT NULL，复合PK|同任务写入顺序|
|channel|text NOT NULL|目标状态通道|
|type|text NULL|序列化类型|
|blob|bytea NOT NULL|pending writes内容，同样不得包含明细|
|task_path|text NOT NULL DEFAULT ''|框架任务路径|

框架当前为thread_id建立辅助索引；业务不复刻其DDL。checkpoint_migrations只给运行角色SELECT，其余三表给专用checkpoint角色SELECT/INSERT/UPDATE/DELETE；setup使用DDL迁移身份。

## 外键、索引和访问矩阵

主键/外键完整列表以001脚本为准。application_logs.request_id故意不设外键，允许请求主记录写入失败时仍审计；event_id用于文件spool补写去重。evaluation_tasks按suite_version+case_id+run_version唯一；conversation_logs按session_id+turn_no唯一。钱包/代币快照不与实时最新标签混用。

|权限组|业务市场数据|会话数据|checkpoint|评测任务|应用日志|
|---|---|---|---|---|---|
|sm_reader|SELECT|无|无|无|无|
|sm_etl|SELECT/INSERT/UPDATE|无|无|无|INSERT|
|sm_session|无|SELECT/INSERT/UPDATE|无|无|INSERT|
|sm_checkpoint|无|无|三表DML，迁移表SELECT|无|无|
|sm_eval|SELECT|无|无|SELECT/INSERT/UPDATE|INSERT|

这五个角色均NOLOGIN；DBA将其分别授予不同LOGIN账号，不把所有权限合并。Schema所有者和备份/清理维护身份独立于服务账号。

内容不构成任何投资建议。
