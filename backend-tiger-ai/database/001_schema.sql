-- Smart Money v1，PostgreSQL 16+ / pgvector 0.8+；首次安装迁移，不可重复执行。
-- 由数据库迁移账号执行；不创建 LangGraph 内部表，不含任何生产凭据。
BEGIN;
CREATE EXTENSION IF NOT EXISTS vector;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
CREATE SCHEMA business;
CREATE SCHEMA evaluation;
CREATE SCHEMA agent_checkpoint;
REVOKE ALL ON SCHEMA business, evaluation, agent_checkpoint FROM PUBLIC;

CREATE DOMAIN business.solana_address AS varchar(44)
  CHECK (VALUE ~ '^[1-9A-HJ-NP-Za-km-z]{32,44}$');
-- 应用层还必须 base58 decode 后验证恰好 32 bytes；SQL 正则仅为第一层。
CREATE DOMAIN business.finite_amount AS numeric(38,12)
  CHECK (VALUE NOT IN ('NaN'::numeric, 'Infinity'::numeric, '-Infinity'::numeric));
CREATE DOMAIN business.unit_ratio AS numeric(12,9)
  CHECK (VALUE >= 0 AND VALUE <= 1);

CREATE TABLE business.data_batches (
  batch_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), -- 不可变快照批次标识
  source text NOT NULL DEFAULT 'dune' CHECK (source = 'dune'), -- 首版唯一链上来源
  chain text NOT NULL DEFAULT 'solana' CHECK (chain = 'solana'), -- 单链限制
  as_of timestamptz NOT NULL, -- 两个窗口的统一右开边界
  source_watermark timestamptz NOT NULL, -- 上游完整数据水位
  source_executions jsonb NOT NULL CHECK (jsonb_typeof(source_executions) = 'array'), -- query_id/execution_id/sql_hash
  metric_version text NOT NULL, -- 指标口径版本
  feature_version text NOT NULL, -- 向量特征与标准化版本
  status text NOT NULL CHECK (status IN ('loading','validated','published','failed')), -- 发布状态
  quality_report jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(quality_report) = 'object'), -- 行数/缺失/去重等质量报告
  created_at timestamptz NOT NULL DEFAULT now(), -- 创建时间
  published_at timestamptz, -- 发布提交时间
  CHECK (source_watermark >= as_of),
  CHECK ((status = 'published') = (published_at IS NOT NULL))
);
CREATE TABLE business.active_snapshot (
  singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton), -- 全库唯一当前指针
  batch_id uuid NOT NULL REFERENCES business.data_batches(batch_id), -- 已发布批次，发布服务校验状态
  updated_at timestamptz NOT NULL DEFAULT now() -- 原子切换时间
);
CREATE TABLE business.wallets (
  wallet_address business.solana_address PRIMARY KEY, -- 钱包地址，区分大小写
  first_seen_at timestamptz NOT NULL, -- Dune 首次观察时间
  ingested_at timestamptz NOT NULL DEFAULT now() -- 首次入库时间
);
CREATE TABLE business.tokens (
  batch_id uuid NOT NULL REFERENCES business.data_batches(batch_id), -- 快照外键
  token_address business.solana_address NOT NULL, -- mint 地址为身份，不以 symbol 为键
  symbol varchar(64), -- 去控制字符后的代币符号
  name varchar(256), -- 展示名称，不可信文本
  decimals smallint NOT NULL CHECK (decimals BETWEEN 0 AND 30), -- 精度
  risk_status text NOT NULL CHECK (risk_status IN ('clear','suspected','blocked','unknown')), -- Dune 证据支持的风险状态
  source_updated_at timestamptz NOT NULL, -- 来源更新时间
  ingested_at timestamptz NOT NULL DEFAULT now(), -- 入库时间
  PRIMARY KEY (batch_id, token_address)
);
CREATE TABLE business.wallet_labels (
  batch_id uuid NOT NULL REFERENCES business.data_batches(batch_id), -- 标签快照
  wallet_address business.solana_address NOT NULL REFERENCES business.wallets(wallet_address), -- 钱包
  label text NOT NULL CHECK (label IN ('short_term','steady','ordinary','suspected_bot','blocked','unknown')), -- 受控标签
  window_days smallint NOT NULL CHECK (window_days IN (30,180)), -- 标签所属独立窗口
  confidence business.unit_ratio NOT NULL, -- 标签置信度，不是收益预测概率
  evidence jsonb NOT NULL CHECK (jsonb_typeof(evidence) = 'array'), -- Dune 查询/规则证据
  label_version text NOT NULL, -- 标签规则版本
  source_updated_at timestamptz NOT NULL, -- 证据时间
  PRIMARY KEY (batch_id, wallet_address, label, window_days)
);
CREATE TABLE business.trades (
  batch_id uuid NOT NULL REFERENCES business.data_batches(batch_id), -- 快照范围
  trade_id text NOT NULL, -- 签名+外层/内层指令+规范化腿，稳定事件键
  tx_signature varchar(100) NOT NULL, -- 原链上签名
  instruction_index integer NOT NULL CHECK (instruction_index >= 0), -- 路由规范化后序号
  wallet_address business.solana_address NOT NULL REFERENCES business.wallets(wallet_address), -- 交易钱包
  token_address business.solana_address NOT NULL, -- 买卖目标 mint
  side text NOT NULL CHECK (side IN ('buy','sell')), -- 路由折叠后的买卖方向
  block_time timestamptz NOT NULL, -- 确认交易时间 UTC
  quantity numeric(60,18) NOT NULL CHECK (quantity > 0 AND quantity <> 'NaN'::numeric), -- 目标代币数量
  value_sol business.finite_amount NOT NULL CHECK (value_sol >= 0), -- 成交时 SOL 计价金额
  allocated_gas_sol business.finite_amount NOT NULL CHECK (allocated_gas_sol >= 0), -- 全交易 Gas 按腿守恒分摊
  quality_status text NOT NULL CHECK (quality_status IN ('valid','quarantined')), -- 隔离行不参与统计
  quality_reasons text[] NOT NULL DEFAULT '{}', -- 缺价/垃圾/成本缺失原因
  source_execution_id text NOT NULL, -- Dune 执行溯源
  ingested_at timestamptz NOT NULL DEFAULT now(), -- 入库时间
  PRIMARY KEY (batch_id, trade_id),
  FOREIGN KEY (batch_id, token_address) REFERENCES business.tokens(batch_id, token_address)
);
CREATE INDEX trades_wallet_time_idx ON business.trades(batch_id, wallet_address, block_time DESC);
CREATE INDEX trades_token_time_idx ON business.trades(batch_id, token_address, side, block_time DESC);
CREATE TABLE business.realized_closures (
  batch_id uuid NOT NULL, -- 已匹配成本的快照
  sell_trade_id text NOT NULL, -- 每个有效卖出事件聚合所有 FIFO 批次，仅计一次平仓
  cost_basis_sol business.finite_amount NOT NULL CHECK (cost_basis_sol >= 0), -- 被卖出部分历史买入本金
  proceeds_sol business.finite_amount NOT NULL CHECK (proceeds_sol >= 0), -- 已出售部分收入
  gas_sol business.finite_amount NOT NULL CHECK (gas_sol >= 0), -- 匹配买入 Gas 加卖出 Gas，分摊不得重复
  realized_pnl_sol numeric(38,12) GENERATED ALWAYS AS (proceeds_sol - cost_basis_sol - gas_sol) STORED, -- SQL 计算净已实现 PnL
  holding_seconds numeric(24,6) NOT NULL CHECK (holding_seconds >= 0 AND holding_seconds <> 'NaN'::numeric), -- 按售出数量加权持有秒数
  source_lots jsonb NOT NULL CHECK (jsonb_typeof(source_lots) = 'array'), -- FIFO 成本批次审计
  PRIMARY KEY (batch_id, sell_trade_id),
  FOREIGN KEY (batch_id, sell_trade_id) REFERENCES business.trades(batch_id, trade_id)
);
CREATE TABLE business.wallet_metrics (
  batch_id uuid NOT NULL REFERENCES business.data_batches(batch_id), -- 原子发布快照
  wallet_address business.solana_address NOT NULL REFERENCES business.wallets(wallet_address), -- 钱包
  window_days smallint NOT NULL CHECK (window_days IN (30,180)), -- 30D/180D 分别聚合
  realized_pnl_sol business.finite_amount NOT NULL, -- 平仓净盈亏含已分摊 Gas
  invested_capital_sol business.finite_amount NOT NULL CHECK (invested_capital_sol >= 0), -- 窗口内全部有效买入本金，非净流入
  roi numeric GENERATED ALWAYS AS (realized_pnl_sol / NULLIF(invested_capital_sol,0)) STORED, -- 比值，非百分数
  winning_closes integer NOT NULL CHECK (winning_closes >= 0), -- 净 PnL 大于零
  losing_closes integer NOT NULL CHECK (losing_closes >= 0), -- 净 PnL 小于零
  breakeven_closes integer NOT NULL CHECK (breakeven_closes >= 0), -- 净 PnL 等于零，不计胜率分母
  closed_trades integer GENERATED ALWAYS AS (winning_closes + losing_closes) STORED, -- 非零收益有效平仓样本数
  win_rate numeric GENERATED ALWAYS AS (winning_closes::numeric / NULLIF(winning_closes + losing_closes,0)) STORED, -- [0,1]，无样本 NULL
  trade_count integer NOT NULL CHECK (trade_count >= 0), -- 有效买卖事件总数，非币种数
  token_count integer NOT NULL CHECK (token_count >= 0), -- 窗口交易 mint 去重数量
  active_days integer NOT NULL CHECK (active_days BETWEEN 0 AND window_days), -- UTC 活跃天数
  median_holding_seconds numeric(24,6) CHECK (median_holding_seconds >= 0 AND median_holding_seconds <> 'NaN'::numeric), -- 持有时间中位数
  daily_pnl_stddev_sol business.finite_amount CHECK (daily_pnl_stddev_sol >= 0), -- 含零交易日的日已实现 PnL 波动
  realized_max_drawdown_sol business.finite_amount CHECK (realized_max_drawdown_sol >= 0), -- 累计已实现曲线回撤，非总资产回撤
  data_coverage business.unit_ratio NOT NULL, -- 完整可用事件占候选事件比例
  eligible boolean NOT NULL DEFAULT false, -- 成本/价格/质量达到展示准入
  exclusion_reasons text[] NOT NULL DEFAULT '{}', -- 不准入原因
  computed_at timestamptz NOT NULL DEFAULT now(), -- 计算时间
  PRIMARY KEY (batch_id, wallet_address, window_days),
  CHECK (winning_closes + losing_closes + breakeven_closes <= trade_count),
  CHECK (token_count <= trade_count)
);
CREATE INDEX wallet_metrics_rank_idx ON business.wallet_metrics(batch_id, window_days, realized_pnl_sol DESC, wallet_address) WHERE eligible;
CREATE TABLE business.wallet_vectors (
  batch_id uuid NOT NULL, -- 必须与指标同一批次
  wallet_address business.solana_address NOT NULL, -- 钱包
  window_days smallint NOT NULL, -- 特征统计窗口
  feature_version text NOT NULL, -- 离线标准化工件版本
  behavior_vector vector(16) NOT NULL CHECK (vector_norm(behavior_vector) > 0), -- 固定 16 维行为向量，非在线文本 embedding
  features jsonb NOT NULL CHECK (jsonb_typeof(features) = 'object'), -- 16 维原始特征和缺失标记
  document_terms text[] NOT NULL, -- 离线分词/受控词项，供真正 BM25
  document_text text NOT NULL, -- 程序模板生成特征证据，不含自由提示词
  label_confidence business.unit_ratio NOT NULL, -- 召回权重使用
  trusted boolean NOT NULL DEFAULT false, -- 通过来源与注入过滤
  created_at timestamptz NOT NULL DEFAULT now(), -- 离线生成时间
  PRIMARY KEY (batch_id, wallet_address, window_days),
  FOREIGN KEY (batch_id, wallet_address, window_days) REFERENCES business.wallet_metrics(batch_id, wallet_address, window_days)
);
CREATE INDEX wallet_vectors_terms_idx ON business.wallet_vectors USING gin(document_terms);
-- 首版采用 materialized CTE 过滤后 exact KNN；不创建会破坏严格先过滤语义的全局 ANN 索引。
CREATE TABLE business.chat_sessions (
  session_id uuid PRIMARY KEY, -- FastGPT session_id，也是 thread_id
  principal_id text NOT NULL, -- API key 映射主体，由服务端赋值
  created_at timestamptz NOT NULL DEFAULT now(), -- 创建时间
  expires_at timestamptz NOT NULL, -- 会话保留截止
  CHECK (expires_at > created_at)
);
CREATE TABLE business.conversation_logs (
  request_id uuid PRIMARY KEY, -- 前端请求幂等键
  session_id uuid NOT NULL REFERENCES business.chat_sessions(session_id), -- 会话归属
  request_hash text NOT NULL, -- 同 request_id 不同内容拒绝
  turn_no integer NOT NULL CHECK (turn_no > 0), -- 会话内序号
  input_text text NOT NULL CHECK (length(input_text) <= 4000), -- 脱敏用户输入
  context_summary jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(context_summary) = 'object'), -- 仅意图/实体/引用，供最近5轮
  intent text CHECK (intent IN ('rank_query','similar_wallet','wallet_evaluate','unknown')), -- 四选一路由
  batch_id uuid REFERENCES business.data_batches(batch_id), -- 本次固定快照
  response_payload jsonb, -- 经校验最终输出/原始结构化降级数据，绝不回灌 State
  status text NOT NULL CHECK (status IN ('running','completed','failed','cancelled')), -- 请求状态
  error_code text, -- 对外安全错误码
  trace_id text, -- Langfuse 关联
  created_at timestamptz NOT NULL DEFAULT now(), -- 接收时间
  completed_at timestamptz, -- 终止时间
  UNIQUE (session_id, turn_no),
  CHECK ((status = 'running') = (completed_at IS NULL))
);
CREATE INDEX conversation_recent_idx ON business.conversation_logs(session_id, turn_no DESC);
CREATE TABLE business.application_logs (
  log_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, -- 日志键
  event_id uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(), -- 文件spool补写幂等事件键
  request_id uuid, -- 可选请求关联；故障时允许无主记录
  level text NOT NULL CHECK (level IN ('DEBUG','INFO','WARNING','ERROR')), -- 分级日志
  event_name text NOT NULL, -- 稳定事件枚举命名
  safe_details jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(safe_details) = 'object'), -- 脱敏信息，无密钥/完整提示词
  created_at timestamptz NOT NULL DEFAULT now() -- 时间
);
CREATE INDEX application_logs_time_idx ON business.application_logs(created_at DESC);
CREATE TABLE evaluation.evaluation_tasks (
  task_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), -- 一次用例执行
  suite_version text NOT NULL, -- 真值数据集版本
  case_id text NOT NULL, -- 逻辑用例编号
  run_version text NOT NULL, -- 回归运行版本，重跑新增行
  app_version text NOT NULL, -- 应用版本
  prompt_version text NOT NULL, -- 提示词版本
  model_versions jsonb NOT NULL CHECK (jsonb_typeof(model_versions) = 'object'), -- 路由和推理实际模型ID
  metric_version text NOT NULL, -- 口径版本
  feature_version text NOT NULL, -- 向量版本
  batch_id uuid NOT NULL REFERENCES business.data_batches(batch_id), -- 真值冻结快照
  test_case jsonb NOT NULL CHECK (jsonb_typeof(test_case) = 'object'), -- turns请求列表/场景/断言
  ground_truth jsonb NOT NULL CHECK (jsonb_typeof(ground_truth) = 'object'), -- SQL基准结果/正确实体/指标
  model_output jsonb, -- 每轮实际结构化输出
  tolerances jsonb NOT NULL DEFAULT '{"sol_abs":"0.000000001","ratio_abs":"0.000001","relative":"0.000001"}', -- 数值容差，不用于钱包/拼写
  score business.unit_ratio, -- 总分0..1
  recall_at_k business.unit_ratio, -- 相似查询召回率
  review_status text NOT NULL DEFAULT 'not_required' CHECK (review_status IN ('not_required','pending','approved','rejected')), -- 人工审核
  reviewer text, -- 审核人
  review_notes text, -- 审核理由
  status text NOT NULL DEFAULT 'not_run' CHECK (status IN ('not_run','running','passed','failed')), -- 未执行/运行中/通过/失败
  error_code text, -- 失败分类
  created_at timestamptz NOT NULL DEFAULT now(), -- 生成时间
  started_at timestamptz, -- 执行开始
  completed_at timestamptz, -- 执行结束
  UNIQUE (suite_version, case_id, run_version),
  CHECK (status <> 'passed' OR (score = 1 AND review_status IN ('not_required','approved'))),
  CHECK (status NOT IN ('passed','failed') OR (score IS NOT NULL AND completed_at IS NOT NULL)),
  CHECK (status <> 'running' OR started_at IS NOT NULL)
);
CREATE INDEX evaluation_status_idx ON evaluation.evaluation_tasks(run_version, status);
COMMIT;
