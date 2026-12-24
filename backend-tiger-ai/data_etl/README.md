# data_etl：离线聚合指标同步

独立 Python 3.12 应用。当前默认 `MockDuneProvider` 从包内合成 fixture 读取数据，不创建 HTTP 客户端、不需要 Dune key。独立 MCP stdio 子进程只发布 `execute_query`、`get_status`、`get_results` 三项工具；在线 Agent 不安装或调用这个 MCP 客户端。

## 安装与运行

先按[根目录说明](../README.md)初始化 `contract_audit.smart_money` 产品结构。当前本机 `data_etl/.env` 使用 `sm_app`，与在线服务连接同一数据库；无需用 ai-auto-audit 的管理员账号运行 ETL。再从本目录执行：

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock setuptools==84.2.1 wheel==0.48.0
.venv/bin/python -m pip install --no-build-isolation --no-deps -e .
cp -n .env.example .env
# 编辑 .env，填写 ETL 专用数据库连接；保持 mock 和 allow_live=false。
.venv/bin/python -m data_etl
```

成功打印 `batch_id`。可显式冻结截止时点，例如 `--as-of 2026-10-30T00:00:00+00:00`；必须为 UTC 零点。在线服务会拒绝超过新鲜度门槛的历史批次。

单独构建镜像时在仓库根目录运行 `docker build -f data_etl/Dockerfile -t smart-money-etl .`。镜像只包含 ETL 包及其依赖，不依赖在线 Agent。

## 核心流程

```mermaid
flowchart LR
    A[MCP / Mock聚合数据] --> B[完整分页与来源契约校验]
    B --> C[钱包指标写入事务]
    C --> D[SQL标准化与16维行为向量]
    D --> E[质量报告与版本记录]
    E --> F[原子发布并切换快照]
```

完整分页、固定截止时间、总行数、字段类型、复合键、Solana 地址及准入条件都要通过校验。零本金保留 ROI 为 NULL，无有效平仓样本保留胜率 NULL；缺行为特征保留已有指标但不造向量。数据库事务失败回滚全部新数据和活动快照指针。相同来源/时点/内容哈希重复执行会复用已发布批次。

金额和比例由上游聚合 SQL 提供或由本地 SQL 生成；本地不下载全链逐笔记录，不建立 `trades` 表。Python 只负责分页、类型校验、任务与事务编排。16 维行为标准化参数随批次写入质量报告，便于复核。

指标、向量、批次、当前快照均写入 `smart_money` schema，不读取或写入 ai-auto-audit 的表。向量类型使用共享 pgvector 扩展，仍为16维交易行为向量。

关键实现：`pipeline.py`、`providers/mock.py`、`models.py`、`mcp_server.py` / `mcp_client.py`、`sql/build_vectors.sql`。异常日志仅记录异常类型与批次引用，不输出 API key 或完整返回体。

## 11 月 12 日后的 Dune 切换

`providers/dune.py` 预留了未来适配器，构造时先检查人工开关、日期、API key、受控 query ID 和 SQL hash；任何一项缺失均在创建网络客户端前拒绝。日期本身不会启用调用。

真正切换前须审核 Dune SQL，将其输出对齐 `WalletAggregate` 契约，并验证 SOL 计价、费用、去重、成本和窗口口径。受控 query 的 `as_of` 参数必须冻结同一截止时点；上游 partial results 不发布。本次未调用真实 Dune，不能把 mock 测试视为真实上游验收。

调度由外部任务平台运行此 CLI；当前不在进程内创建常驻定时器。建议每日 UTC 00:30 执行，失败由调度平台告警并复用相同截止时点重试。


## 默认1000条合成数据

默认包内wallets.json现有1000条“钱包＋窗口”记录、501个钱包，包含原27条及两个指定参照钱包；旧样例保存为wallets_legacy_v1.json。主文件、manifest、独立gold和固定种子生成器见[数据设计](../docs/wallet_test_data.md)。

从仓库根目录可用 `.venv/bin/python scripts/generate_wallet_fixture.py` 复现文件，不连接数据库。
实际导入仍从data_etl目录运行 `../.venv/bin/python -m data_etl`，按data_etl/.env发布新批次，不覆盖旧批次。
默认不设置ETL_MOCK_FIXTURE_PATH；需要隔离回归时可显式指向旧样例的绝对路径，该配置会传给MCP子进程。
修改默认文件后不应继续使用旧的固定榜单预期；小样例回归和1000条检索评测已分开。


## 本机1000条同步与重复检查

已在2026-11-16将当前1000条wallets.json同步至contract_audit.smart_money；同步及幂等核验见[本机验证记录](../reports/wallet-sync-validation-20261116.md)。下列同步命令已实际重复执行并复用同一批次：

```bash
cd /Users/your-name/vscode/fin-tiger-ai/backend-tiger-ai/data_etl
../.venv/bin/python -m data_etl
```

它读取本目录.env；当前ETL_SOURCE_MODE=mock且默认fixture为1000条主文件。请勿用仓库根目录的相对.env误指向其他数据库。同步后从仓库根目录做只读逐条检查：

```bash
cd /Users/your-name/vscode/fin-tiger-ai/backend-tiger-ai
.venv/bin/python scripts/check_wallet_fixture.py --report reports/wallet-sync-check.json
```

检查覆盖活动批次、新鲜度、1000条完整源字段、指标公式、向量重算、缩放参数、质量报告及应用读库一致性；返回码0表示通过。942条向量是当前1000条语料的正常结果，剩余58条为不合格或缺行为特征，不应填零补向量。

同日同内容/版本幂等复用，跨UTC日期发布新批次，历史不会被覆盖。复用旧批次不会强制回切当前活动指针，若同期发布过其他数据，必须以检查结果确认活动快照。使用新快照演示Q9前需重查Q6，旧会话来源不会自动换批次。

## 评测期间暂停同步

进程级开关ETL_SYNC_ENABLED=false会在连接数据库/抓取前停止同步。持久冻结请在仓库根目录使用 `.venv/bin/python -m smart_money_agent.experiment_cli setup` 后执行 `freeze`；发布锁内复查和数据库active_snapshot触发器共同防止在途/旧进程发布。恢复用 `unfreeze`，若另外设过环境变量也要恢复true。详见[十题评测手册](../docs/ten_question_evaluation.md)。冻结仍受快照时效限制，不绕过DATA_STALE。
