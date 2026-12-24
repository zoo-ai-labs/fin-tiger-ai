# FinTiger AI — Backend

> 当前十三题v2已实现：TOP8/TOP3、新目标、Q6/Q8/Q10最多5、Q9每项3合并12。默认试卷`smart-money-thirteen-q-v2`；一键入口支持`--mode baseline/optimized/both`、`--questions`、`--rounds`。当前命令与评分口径见[设计文档11.12](docs/design.md#evaluation-v2)。本次298项后端、48项前端检查通过；正式库试卷已建立，真实模型轮次仅planned。下方旧版本说明以本节为准。


本次交付包含两个可独立安装、启动的 Python 3.12 子系统。在线采用LangChain Core Runnable实现一个SingleAgent，按意图选择榜单、相似检索或评价处理器。当前只使用合成 Dune 数据，**不会实际调用 Dune**。模型默认也使用本地模拟器，便于完整运行九问业务与安全回归；真实模型适配器可单独配置。

当前标准Q3已更新为“最近30天Solana胜率TOP5的钱包地址？”，使用Jev分类、受限ReAct与固定SQL胜率排名，前端只显示排名、钱包地址、胜率。问法、测试和评测已同步，旧双窗口比较另作兼容入口。详见[设计14.6](docs/design.md#section-14-6)。

| 子系统 | 职责 | 入口 |
|---|---|---|
| [data_etl](data_etl/README.md) | MCP 获取 mock 聚合指标，校验、构建行为向量，原子发布快照 | `python -m data_etl` |
| [smart_money_agent](smart_money_agent/README.md) | 九问路由、只读 SQL、可切换的RAG基线/优化检索、Q4～Q6总结与点评、会话与日志 | `python -m smart_money_agent` |

只支持 Solana；不建立本地 `trades` 表。逐笔交易追问返回经过地址校验的 Solana Explorer 链接。合成指标来源保存在 `meta.is_mock` / `meta.data_source`，对外message不再追加“模拟数据”话术。合成指标不能用于判断真实钱包收益。

前端/FastGPT只需固定HTTP示例、暂不准备数据库时，可直接启动[独立 Mock HTTP 接口](docs/mock_http_api.md)（默认端口8001）。

数据库分工与逐表清单见[设计文档第10.0节](docs/design.md#storage-boundary)：13张物理表和证据视图统一在 `smart_money` schema，只有 `smart_money.wallet_vectors.behavior_vector` 使用 `vector(16)`。本机配置与 ai-auto-audit 共用 `127.0.0.1:5432/contract_audit`，应用使用独立账号 `sm_app`；实际密码仅保存在各子系统被忽略的 `.env` 中。共享 pgvector 保留在原扩展位置，不复用另一产品的表或向量记录。

Q7已支持“请解释 PnL、胜率、ROI、交易次数这四个交易指标分别是什么意思？”：Jev分类后读取项目词典，前端按名称/含义展示，不依赖市场快照或GLM。调用链、口径和回归命令见[设计14.7](docs/design.md#section-14-7)。更新后重启后端并刷新前端，用新请求测试；不需要ETL或数据库迁移。

## 快速运行：Docker Compose

这是可选的独立开发部署，与下方共用 contract_audit 的本机配置不同。需要 Docker Compose。以下命令从仓库根目录执行，创建独立开发数据库，同样使用 smart_money schema。两个应用运行在 `internal` 网络，默认无法访问外部 Dune 或模型服务；构建镜像时需要下载依赖。

```bash
python3 deploy/dev_env.py
docker compose up -d db
docker compose --profile tools run --rm migrate
docker compose --profile tools run --rm etl
docker compose up -d --build agent
```

`dev_env.py` 生成独立数据库密码与 API key，文件权限为 `0600`，已有 `.env` 会拒绝覆盖。`migrate` 是独立迁移任务，API 启动不执行 DDL；只有迁移任务接收管理员凭据，ETL 与在线服务分别使用受限账号。重跑 `migrate` 会把开发账号密码设为当前 `.env` 中的值。

从 `.env` 中取得 `AGENT_API_KEYS` 对象的 key，在 FastGPT HTTP 节点或本地终端中设置 `CHAT_API_KEY`。然后调用：

```bash
export CHAT_API_KEY='替换为生成的开发API key'
curl -s http://127.0.0.1:8000/v1/chat \
  -H "X-API-Key: $CHAT_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"request_id":"523852f9-e46a-4893-a586-e4a07a70e111","session_id":"be5bf958-4a9c-4f10-a0e8-207abddc41dc","message":"最近30天，Solana上收益最好的5个交易高手是谁？"}'
```

对同一次 HTTP 重试复用 `request_id`；新问题使用新 `request_id`。多轮对话复用 `session_id`。同一 ID 携带不同内容会返回 `IDEMPOTENCY_CONFLICT`。同会话不同主体不能读取或覆盖对方上下文。

每日 UTC 零点为快照截止时间，默认 24 小时后拒绝陈旧数据。固定历史数据测试可设置 `AGENT_SNAPSHOT_FRESHNESS_CHECK_ENABLED=false`，重启后端后跳过过期检查；不存在、未发布、撤销或未来时间的快照仍不可用。开关默认 `true`，不刷新数据、不修改快照日期、不解除评测冻结。开发中再次运行 `etl` 可发布当天快照；相同数据、同截止时间会复用已有批次。停止服务使用 `docker compose down`，数据库保留在命名卷中。详见[快照时效配置](docs/design.md#snapshot-freshness-switch)。

## 本地 Python 安装

两个包各有 `pyproject.toml`、`requirements.lock` 和 Dockerfile，可分别构建；生产运行不要求同时安装另一个包。各 lock 固定了本次联测环境解析出的 Python 3.12/Linux 依赖版本，未包含 wheel 哈希。升级后重新测试并运行 `python scripts/lock_dependencies.py`。

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pip install --no-build-isolation --no-deps -e data_etl -e smart_money_agent
```

本机共库配置：PostgreSQL 为 `127.0.0.1:5432/contract_audit`，schema 为 `smart_money`，产品账号为 `sm_app`。管理员先创建该 schema 并将其所有权或 USAGE/CREATE 权限交给产品账号，且确认已安装 pgvector。ETL、reader、session 的本机私有 `.env` 已指向此账号；Jev/GLM 配置不受此次数据库改动影响。

从仓库根目录显式初始化产品表结构：

```bash
.venv/bin/python scripts/bootstrap.py --env-file data_etl/.env
```

命令读取 `ETL_DATABASE_DSN`，默认只在 smart_money 内初始化13张表、类型、函数和视图（schema版本1），不创建全局角色，不修改 shared public 权限，不移动旧 business/evaluation 数据。运行账号需拥有本产品对象；重复运行检查已有版本。旧 `database/*.sql` 和历史备份文件不用于当前安装。不要在已有旧数据上把重新初始化当成迁移。

`--mock-logins` / `--restricted-roles` / `--install-vector` 是显式管理员选项，供隔离测试或独立部署使用；当前已建账号的共享库初始化不要添加这些参数。开发环境按要求复用同一产品账号，reader池仍强制只读事务；生产保留不同读/会话账号校验。共享示例文件只包含密码占位符，实际密码放私有 `.env`。从对应目录启动：

```bash
cd data_etl
../.venv/bin/python -m data_etl
```

另一个终端：

```bash
cd smart_money_agent
../.venv/bin/python -m smart_money_agent
```

## 已编码的两项 P0 安全机制

1. **防恶意 Prompt 注入**：输入检测覆盖常见覆盖指令、角色伪造、密钥索取和交易执行意图；每次工具调用还必须经过 `ToolGate`，只允许当前业务注册工具及服务端核实的参数。SQL 模板和模型 endpoint 均固定或白名单化。只读数据库账号从权限层拒绝写操作；系统未提供签名、转账、任意 SQL、Shell 或任意 URL 工具。检测器不是最终权限边界。
2. **数值由 SQL 计算**：PnL/ROI/胜率、筛选、排序、相似度、BM25/RRF、向量预处理与展示舍入在 SQL 中完成。解读模型只收到不含金额的事实 ID 与含义码，输出只能选择授权事实引用；程序按固定模板回填 SQL 字符串。模型自写数字、算式、自由文本、越权事实 ID 或错误用途引用均被拒绝。修复预算耗尽时保留 SQL 数据、返回 `analysis=null`，不展示模型臆造结论。

关键代码已有注释。模型网络调用有超时、有限重试、共享重试预算与严格 JSON/schema 校验；请求有总时限。日志使用允许字段、异常类型与请求引用，避免写入密钥、完整 Prompt 或模型原文；审计落库失败有本地缓冲。Langfuse 默认关闭，不影响业务可用性。

## 测试

2026-11-09共库schema适配回归：**281项通过，10项真实Jev用例排除，无失败或跳过**；覆盖无CREATEROLE产品账号初始化、ETL/Q1、共享public与另一产品对象保持不变，见[本次报告](reports/smart-money-schema-20261109.md)。

2026-11-08 TypeSafe原生Jev接入阶段的完整 PostgreSQL/pgvector 离线回归：**275 项通过，10项真实模型用例明确排除，无失败或跳过**，见[原生接入报告](reports/jev-native-integration-20261108.md)。后续代理改动的90项定向测试通过，异常日志相关5项通过；本机代理下真实Jev Q1现已通过（1项通过、9项未选中），见[最新代理排障记录](reports/jev-proxy-q1-20261108.md)。完整真实九问/工具决策与GLM联调尚未全部完成，历史覆盖率不作为本次覆盖率。

```bash
.venv/bin/python -m pytest -q -m 'not live_jev'
```

真实Jev＋已有PostgreSQL完整联调需单独设置 `SM_RUN_LIVE_JEV=1` 并运行 `tests/test_jev_live.py`，见[在线模型说明](smart_money_agent/README.md#配置真实模型)和[设计11.5.5](docs/design.md#1155-真实jev与已有postgresql完整联调)。2026-11-09起该live入口从API执行真实SQL和响应持久化，不再使用内存仓储；Q7/Q8还调用真实GLM。原 `TestNineQuestionRouting` 仍是mock单测，不会因.env切换live而变成付费请求。

未设置 `SM_TEST_ADMIN_DSN` 时，PostgreSQL 集成用例会显示 **skipped**，不能把这一结果当作完整验收。完整测试需在本机专用 PostgreSQL/pgvector 实例运行。用例中的开发 LOGIN 不设置密码，所以应使用隔离的本机 trust 测试集群，不能直接把带 SCRAM 密码的业务库连接替换进来。例如已安装 PostgreSQL 16、pgvector，且55439端口空闲时：

```bash
TEST_PG_DIR="$(mktemp -d /tmp/smart-money-test-pg.XXXXXX)"
initdb -D "$TEST_PG_DIR" -U sm_test_admin -A trust
pg_ctl -D "$TEST_PG_DIR" -l "$TEST_PG_DIR/server.log" -o '-h 127.0.0.1 -p 55439' start
export SM_TEST_ADMIN_DSN='host=127.0.0.1 port=55439 dbname=postgres user=sm_test_admin connect_timeout=3'
.venv/bin/python -m pytest -q --cov=data_etl/src/data_etl --cov=smart_money_agent/src/smart_money_agent
.venv/bin/ruff check data_etl smart_money_agent scripts deploy tests
pg_ctl -D "$TEST_PG_DIR" stop
```

测试创建随机 `sm_test_*` 数据库并在结束后只清理该库；需要创建数据库、创建角色和安装扩展权限。用例覆盖九问、严格 Q9 阈值、Q5 候选归属、SQL 数值空值、安全门禁、模型坏输出/重试/超时、MCP 协议、ETL 完整分页与事务回滚、真实数据库权限和会话控制摘要/请求账本恢复。

## 多轮次九问评测

评测CLI默认3轮共27次响应，Q3/Q7/Q8及独立Q9已更新；Q4—Q6仍保留历史兼容编号（旧Q6为180D、旧Q5回指Q4）。现行Q9专项使用`--cases evaluation/q9_filtered_cases_v1.json`；当前第二阶段请使用`--cases evaluation/rag_cases_v6.json`：Q4短线相似、Q5通用180天相似、Q6 Top20差异化代表；新版专项测试见[验证记录](reports/rag-v3-validation-20261115.md)。报告保留每题问题、答案、断言与得分、各轮总分以及逐题跨轮均分；冻结题集、轮数、数据批次与配置，不用重试次数代替样本。具体命令见[在线包评测说明](smart_money_agent/README.md#多轮次评测)，测试类与职责见[设计11.5](docs/design.md#115-测试类与职责)。

## 后续真实接入

Dune 计划于 2026-11-12 左右接入。日期到达**不会自动切换**；仍需显式设置 `ETL_SOURCE_MODE=dune`、`ETL_ALLOW_LIVE_DUNE=true`，配置 API key、受控 `wallet_metrics` query ID、已审核 SQL hash 与正式指标版本，并核验真实结果字段、SOL 计价与成本口径。当前真实 Dune 流量、数据准确性和性能尚未验收。

真实模型与 Dune 模式独立，可先用 mock 指标联调真实模型。需要配置真实模型 deployment ID、API key、HTTPS endpoint 和允许主机，并在部署层单独放行所需模型/Langfuse 出站地址；保持在线容器禁止 Dune 出站。不要把开发 Compose 的整张网络开放当作生产网络策略。

[业务需求](docs/requirement.md) · [技术设计](docs/design.md) · [离线运行说明](data_etl/README.md) · [在线与 FastGPT 说明](smart_money_agent/README.md)

Q4～Q6最新基线、启动配置及两阶段对照评测见[RAG基线说明](docs/rag_baseline.md)。Q4/Q5在AGENT_RAG_OPTIMIZATION_ENABLED=false时走单路余弦基线，true时走词项扩展、混合召回及相关性重排；Q6在固定Top20内分别采用盈利顺序或MMR多样性选择。切换需重启。

默认mock钱包语料已扩充为1000条窗口记录（保留原27条），生成、同步、旧样例管理和两种RAG对照见[数据设计](docs/wallet_test_data.md)。此前回归验证使用独立临时库；本机contract_audit.smart_money现已同步1000条，重复同步及只读核验命令见[本机同步记录](reports/wallet-sync-validation-20261116.md)。


Q9现行规则：当前有效快照的30天全库，PnL>0、胜率>70%、交易次数≥2，按盈亏降序最多10个；无需先执行Q6。独立专项题集evaluation/q9_filtered_cases_v1.json，测试tests/test_filtered_watchlist.py；显式原Q6池问法保留兼容，旧q6_q9_cases_v1.json只验收旧范围。

相似查询更新（2026-11-17）：Q4/Q5改用PnL、ROI、胜率、交易次数四项指标，展示原始余弦相似度[-1,1]与余弦距离，取消综合分/行为特征。数据库表与ETL无需迁移；重启后端并新建对话。两模式默认结果可能相同，新评测题集为evaluation/rag_cases_v6.json，详见[设计第8章](docs/design.md#section-8)。

Q6现先用两句话概括所选代表差异（胜率和PnL优先），再展示四指标表格；原Top20/代表选择与Q9范围不变。重启后端、刷新已构建前端并新建对话验证；详见[设计8.8](docs/design.md#section-8-8)。

Q8、Q9已统一为只使用和展示PnL、ROI、胜率、交易次数。Q8用三句话概括指定钱包180天表现；Q9在当前有效快照的30天全库独立筛选，不依赖Q6，六列表格为排名/地址/四指标。新data.kind分别为wallet_profile、wallet_watchlist；旧缓存版本不符请使用新请求重查。无需ETL或数据库迁移，重启后端、刷新/重建前端即可。详见[设计14.8](docs/design.md#section-14-8)。

2026-11-18补齐前端旧响应兼容：即使Q8/Q9收到旧版kind，也固定只展示四指标，隐藏额外指标及旧解读。请刷新前端；生产/preview页面需发布`/Users/your-name/vscode/fin-tiger-ai/front-tiger-ai`中`npm run build`生成的新dist，单独重启后端不会替换页面资源。

未知问题现统一提示：“你好，我支持查询 Solana 聪明钱收益、找相似钱包、解读交易指标和筛选观察清单，欢迎换个问题试试。”正常服务与Mock接口共用固定话术；重启所使用的后端，用新对话/新请求测试即可，无需前端改动。默认保持`AGENT_UNKNOWN_FALLBACK_ENABLED=true`，详见[设计14.9](docs/design.md#section-14-9)。

现行Q9为独立filtered_watchlist场景，可在新会话直接执行；原Q6范围只在显式引用时走兼容diverse_watchlist。新专项题集为`evaluation/q9_filtered_cases_v1.json`，默认九问题集Q9也已更新。部署需重启后端并刷新/发布前端，无需迁移、ETL或向量重建。

## 十题SQL标准数据集：独立手工命令

已提供`python -m smart_money_agent.dataset_cli`的preview/build/validate/export。它不调用业务API或模型，不改钱包数据，只向eval_dataset保存专用10题及SQL结构化参考；Q7/Q10和文字仍待人工审核。相同版本可重复执行且不重复插入，内容改变需新版本。详细命令、测试和SQL复核见[建集操作手册](docs/evaluation_dataset.md)。

```bash
.venv/bin/python -m smart_money_agent.dataset_cli preview --dataset-version smart-money-ten-q-v1 --output reports/ten-questions-v1.preview.json
.venv/bin/python -m smart_money_agent.dataset_cli build --dataset-version smart-money-ten-q-v1 --preview-file reports/ten-questions-v1.preview.json
.venv/bin/python -m smart_money_agent.dataset_cli validate --dataset-version smart-money-ten-q-v1 --require-fresh --output reports/ten-questions-v1.validation.json
```

以上命令从smart-money仓库根目录执行。默认使用smart_money_agent/.env，可用EVAL_DATABASE_DSN指定评测账号；没有数据库迁移，不修改旧评测版本。本功能不替代后续API两轮执行和业务标签统计。

## 十题冻结与产品评测

推荐[一键总体评测](docs/design.md#section-11-10)：先执行全部基线轮次，再执行全部RAG优化轮次，自动展示每轮名称、TP/FN/FP/TN及Accuracy/Precision/Recall/F1，并导出Markdown、CSV、JSON。首次需setup及有效标准集；从仓库根目录执行：

```bash
AGENT_MODEL_MODE=live .venv/bin/python -m smart_money_agent.eval_suite_cli
```

默认每种模式1轮10题、自动生成唯一组名；加`--rounds 3`每种模式跑3轮。读既有结果用`python -m smart_money_agent.eval_suite_cli report --run-key 实际组名`。报告保存在reports/evaluations/组名/；live会调用真实模型，数据自动冻结并保持冻结，不自动更新标准答案。

[设计文档11.9：完整10题单独基线、单独优化、一次双模式及结果查看](docs/design.md#section-11-9)提供三种执行方式的完整可复制命令。

[手工评测操作手册](docs/ten_question_evaluation.md)提供冻结、SQL建集校验、单独基线/优化、单题、两模式多轮与结果查询命令。仓库根目录使用 `.venv/bin/python -m smart_money_agent.experiment_cli --help`；首次运行setup增量迁移，评测前freeze，结束后unfreeze。当前Q7固定TP、Q10固定FN，实际分类仍单独保存。

成员单题测试：[Q1基线/优化配置及结果查看](docs/ten_question_evaluation.md#q1-single-evaluation) · [Q4基线/RAG优化及结果查看](docs/ten_question_evaluation.md#q4-single-evaluation)。Q1不经过RAG；检索优化对照优先参考Q4。

[设计文档11.8：Q4、Q1单题/联合的基线与优化评测及结果查看](docs/design.md#section-11-8)直接提供可复制命令、报告字段和重跑说明。

原问题多次对照：[重复测试与Langfuse看板操作指南](docs/repeat_monitoring.md)及[设计12.7](docs/design.md#repeat-monitoring)。`python -m smart_money_agent.repeat_cli --dataset-version CURRENT_VERSION --questions Q10 --repeats 10 --mode both`交替执行两种模式，统计耗时、Token、实际正确性与结果稳定性，并自动创建看板；需启用Langfuse实验及内容采集。
