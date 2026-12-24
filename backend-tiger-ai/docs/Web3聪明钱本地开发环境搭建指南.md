# Web3聪明钱本地开发环境搭建指南

本地 PostgreSQL 与 pgvector   本地 mock 数据入库   Python 后端与 React 前端

适用对象：首次接手项目的开发者。按本文完成软件安装、数据库创建、表结构初始化、数据导入和前后端启动，即可在自己的电脑上运行应用。数据全程来自项目本地 mock 文件，不调用 Dune，不使用 Docker。

版本日期：2026年11月30日。命令适用于 macOS 和 Linux；Windows 建议使用 WSL2，并在同一 WSL 环境安装下列组件。首次下载依赖需要网络；后续 mock 数据导入及模拟模型运行不需要 Dune 或模型服务。

## 1 准备基础环境

| 组件 | 要求 | 用途 |
| --- | --- | --- |
| Git | 可用版本 | 拉取和更新前后端源码 |
| Python 与 pip venv | 建议 Python 3.12 | 运行后端 ETL 和测试 |
| Node.js 与 npm | Node.js 22 或以上 | 安装和运行 React 与 Vite 前端 |
| PostgreSQL | 建议版本 16 | 保存钱包数据 向量 会话和日志 |
| pgvector | 与 PostgreSQL 服务端版本匹配 | 在数据库内提供 vector 类型 |
| psql | 与 PostgreSQL 配套 | 管理员建库和数据检查 |
| 编辑器与浏览器 | 例如 VS Code 和 Chrome | 开发和页面调试 |

通过操作系统安装器或包管理器安装软件，并确认命令已加入 PATH。pgvector 必须安装到实际运行的 PostgreSQL 对应实例，随后在目标数据库中启用扩展。

## 2 获取源码

```text
workspace/
  smart-money/   # 后端 ETL 数据库脚本 测试
  chatbot/       # 前端和API转发层
```

从项目维护者取得两个项目的源码或仓库访问权限，使用配套版本。本文所有目录均相对于你自己的源码位置，不需要复用原开发者的电脑路径。

## 3 安装依赖并创建数据库

### 3.1 安装 Python 开发依赖

执行位置：smart-money 根目录。使用一个共享虚拟环境安装 ETL 和后端。

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pip install --no-build-isolation --no-deps \
  -e data_etl -e smart_money_agent
```

React FastAPI LangChain 数据库驱动和开发测试工具由项目依赖安装，无需逐个安装。前端依赖在启动前使用 npm ci 安装。

### 3.2 使用管理员创建账号和数据库

先启动本机 PostgreSQL 服务。以下在系统终端执行；postgres 替换为本机实际管理员账号。

```bash
psql -h 127.0.0.1 -p 5432 -U postgres -d postgres -W
```

连接成功后，在 psql 中逐条执行以下 SQL 和反斜杠命令。适用于首次安装的新环境；已有账号或数据库请先检查后复用。

```text
CREATE ROLE sm_app LOGIN;
\password sm_app

CREATE DATABASE smart_money
  OWNER sm_app
  ENCODING 'UTF8'
  TEMPLATE template0;

\connect smart_money
CREATE EXTENSION IF NOT EXISTS vector;
CREATE SCHEMA IF NOT EXISTS smart_money
  AUTHORIZATION sm_app;
```

\\password 会交互式要求输入数据库密码，后续 ETL 和后端使用同一密码。本地开发采用产品账号拥有项目对象的方案，查询连接池仍使用只读事务。

### 3.3 确认扩展可用

```text
SELECT extname, extversion
FROM pg_extension WHERE extname = 'vector';
\q
```

应返回 vector 扩展及版本。若提示 extension vector is not available，先为当前 PostgreSQL 服务端安装匹配的 pgvector，再重新启用扩展。仅安装 Python 包无法提供数据库扩展。

## 4 配置 ETL 并初始化表结构

### 4.1 创建 ETL 配置

执行位置：smart-money 根目录。已有配置文件时保留并编辑，不覆盖。

```bash
cp -n data_etl/.env.example data_etl/.env
```

将 data_etl/.env 配置为以下内容。DB_PASSWORD 必须替换为刚设置的数据库密码；若密码含 @ : / # 等 URL 保留字符，需要进行 URL 编码。

```dotenv
ETL_DATABASE_DSN=postgresql://sm_app:REPLACE_WITH_DATABASE_PASSWORD@127.0.0.1:5432/smart_money
ETL_SYNC_ENABLED=true
ETL_SOURCE_MODE=mock
ETL_ALLOW_LIVE_DUNE=false
ETL_PAGE_SIZE=100
ETL_MAX_PAGES=1000
ETL_BATCH_TIMEOUT=1200
ETL_METRIC_VERSION=mock-metrics-v1
ETL_FEATURE_VERSION=behavior16-log-z-v1
```

默认不设置 ETL_MOCK_FIXTURE_PATH，数据取自 data_etl/src/data_etl/fixtures/wallets.json。需要自定义数据时，将该变量设置为符合项目数据契约的本地文件绝对路径。无需填写任何 ETL_DUNE_\* 配置。

### 4.2 执行当前建表入口

```bash
.venv/bin/python scripts/bootstrap.py --env-file data_etl/.env
```

执行关系：bootstrap.py 读取 ETL_DATABASE_DSN，检查 vector 扩展和 schema 版本，首次初始化时执行 database/current/001_schema.sql，创建表 索引 类型 函数 触发器和视图。

| 阶段 | 入口 | 职责 |
| --- | --- | --- |
| 创建空数据库 | psql 中的 CREATE DATABASE | 创建 PostgreSQL 数据库 |
| 创建项目结构 | scripts/bootstrap.py | 创建 smart_money 内的表和相关对象 |
| 导入业务数据 | python -m data_etl | 读取本地文件 写入数据库 发布快照 |

本方案不添加 --mock-logins 或 --restricted-roles。不要执行历史 database/001_schema.sql 或把 database 目录下所有 SQL 按文件名依次执行。当前初始化由 bootstrap.py 管理。

已有库重复执行入口会检查版本，不会自动完成任意旧版迁移。如果终端已导出 SM_MIGRATION_DSN 或 ETL_DATABASE_DSN，它们会优先于文件连接，请先确认目标库。

## 5 验证结构并导入本地 mock 数据

### 5.1 检查表结构

在系统终端使用产品账号连接。后续 SQL 均在 psql 内执行。

```text
psql -h 127.0.0.1 -p 5432 -U sm_app -d smart_money -W
\dt smart_money.*
\dv smart_money.*
SELECT * FROM smart_money.smart_money_schema_version;
\q
```

预期 schema 版本为 1。主要对象如下。

| 用途 | 主要对象 |
| --- | --- |
| 批次与当前快照 | data_batches  active_snapshot |
| 钱包指标与向量 | wallet_metrics  wallet_vectors |
| 会话与日志 | chat_sessions  conversation_logs  application_logs |
| 评测 | eval_dataset  eval_runs  eval_results  eval_summaries |
| 控制和证据 | smart_money_rate_limits  eval_freeze<br>smart_money_schema_version  wallet_evidence 视图 |

### 5.2 执行本地 mock 数据导入

执行位置：smart-money/data_etl。ETL 从当前目录读取 .env。

```bash
../.venv/bin/python -m data_etl
```

程序通过本地 MCP stdio 子进程读取 mock 文件，校验指标，写入数据库，构建行为向量并发布活动快照。MockDuneProvider 名称及 source=mock_dune 是内部标记，不代表访问了 Dune。成功后打印 batch_id，任务随即退出。

当前自带数据为 1000 条钱包与窗口组合记录，包含 501 个钱包。向量数可少于指标数，因为缺少特征或不符合条件的记录不生成向量。

### 5.3 检查导入结果

重新使用上面的 psql 命令连接后执行：

```sql
SELECT count(*) FROM smart_money.wallet_metrics;
SELECT count(*) FROM smart_money.wallet_vectors;
SELECT b.batch_id, b.status, b.as_of
FROM smart_money.active_snapshot AS s
JOIN smart_money.data_batches AS b ON b.batch_id = s.batch_id;
```

应看到非零数据和 published 活动批次。只有表结构没有数据时，钱包查询无法返回正常结果。

## 6 配置后端基础参数

执行位置：smart-money 根目录。创建 smart_money_agent/.env。

```bash
cp -n smart_money_agent/.env.example smart_money_agent/.env
```

将以下示例填入该文件。DB_PASSWORD 与 ETL 一致；dev-CHANGE_ME 和 READY_KEY_CHANGE_ME 分别替换为不同的随机密钥。不要使用模板中的 contract_audit 连接。

```dotenv
AGENT_ENVIRONMENT=dev
AGENT_DEMO_MODE=false
AGENT_INPUT_GUARD_ENABLED=true
AGENT_UNKNOWN_FALLBACK_ENABLED=true

AGENT_READER_DSN=postgresql://sm_app:REPLACE_WITH_DATABASE_PASSWORD@127.0.0.1:5432/smart_money
AGENT_SESSION_DSN=postgresql://sm_app:REPLACE_WITH_DATABASE_PASSWORD@127.0.0.1:5432/smart_money
AGENT_API_KEYS={"dev-CHANGE_ME":"local-dev"}
AGENT_READY_KEY=READY_KEY_CHANGE_ME
AGENT_MODEL_MODE=mock

AGENT_REQUEST_TIMEOUT=45
AGENT_ROUTER_TIMEOUT=3
AGENT_MODEL_TIMEOUT=12
AGENT_SQL_TIMEOUT_MS=3000
AGENT_NETWORK_RETRIES=2
AGENT_JSON_RETRIES=2
AGENT_MAX_TOOL_CALLS=4
AGENT_DATA_MAX_AGE_HOURS=24
AGENT_PRINCIPAL_RATE_PER_MINUTE=120
AGENT_IP_RATE_PER_MINUTE=60
AGENT_MINIMUM_CLOSES=20

AGENT_RAG_OPTIMIZATION_ENABLED=false
AGENT_RAG_MODE=baseline
AGENT_RAG_CANDIDATE_LIMIT=20
AGENT_RAG_MIN_STYLE_SIMILARITY=0.35
AGENT_RAG_MIN_COSINE_SIMILARITY=-1
AGENT_LOG_DIR=logs

AGENT_LANGFUSE_ENABLED=false
AGENT_LANGFUSE_CAPTURE_CONTENT=false
AGENT_LANGFUSE_EXPERIMENTS_ENABLED=false
```

超时除 SQL 为毫秒外均为秒。API_KEYS 是 API Key 到调用主体的 JSON 映射。READER_DSN 用于事实查询，SESSION_DSN 用于会话和响应等写入。READY_KEY 是独立的内部就绪检查密钥。

生成随机密钥，在 smart-money 根目录执行两次并分别填入：

```bash
.venv/bin/python -c "import secrets; print(secrets.token_urlsafe(32))"
```

RAG 显式布尔开关优先于 RAG_MODE。数据年龄按快照截止时间 as_of 计算，默认截止点为当天 UTC 零点；不是从导入完成时起重新计算 24 小时。

## 7 可选的真实模型配置

首次跑通保持 AGENT_MODEL_MODE=mock，无需任何模型账号。若要用真实模型处理同一份本地 mock 数据，在后端 .env 中补充或替换以下配置。钱包数据源仍保持 mock，仍不调用 Dune。

```dotenv
AGENT_MODEL_MODE=live

# Jev 路由与工具决策
AGENT_ROUTER_PROTOCOL=typesafe
AGENT_ROUTER_BASE_URL=https://api.typesafe.ai/v1/systemone
AGENT_ROUTER_MODEL_ID=jev-latest
AGENT_ROUTER_API_KEY=JEV_KEY_CHANGE_ME
AGENT_ROUTER_TRUST_ENV=false
AGENT_ROUTER_TIMEOUT=3
AGENT_ROUTER_MAX_TOKENS=2048

# GLM 解读
AGENT_REASONER_BASE_URL=https://open.bigmodel.cn/api/paas/v4
AGENT_REASONER_MODEL_ID=glm-5.3
AGENT_REASONER_API_KEY=GLM_KEY_CHANGE_ME
AGENT_REASONER_REASONING_EFFORT=low
AGENT_REASONER_MAX_TOKENS=4096
AGENT_MODEL_TIMEOUT=12

AGENT_MODEL_ALLOWED_HOSTS=["api.typesafe.ai","open.bigmodel.cn"]
```

以上地址和模型 ID 为项目模板示例，必须与实际账号可用的服务一致。live 模式同时校验两个服务的密钥 模型标识 HTTPS 地址和主机白名单。

Jev 的 typesafe 原生协议不同于 Chat Completions。ROUTER_MAX_TOKENS 仅用于显式 openai 协议的兼容网关；原生 Jev 不发送该字段。GLM 配置用于解读，不用于路由决策。

### 需要代理时

仅当本机访问 Jev 需要代理时，设置 AGENT_ROUTER_TRUST_ENV=true，并在启动后端的同一个终端导出实际 HTTP 代理地址：

```bash
export HTTPS_PROXY=http://127.0.0.1:实际HTTP代理端口
export NO_PROXY=localhost,127.0.0.1
```

这些代理变量需要进入终端进程环境，仅写在业务 .env 中不会自动导出。代理端口使用开发者自己的实际值。修改后端配置后重启服务。

### 数据源与模型开关分别控制

| 数据源 | 模型模式 | 实际行为 |
| --- | --- | --- |
| mock | mock | 本地文件入库与模拟模型 完成全流程开发 |
| mock | live | 同一本地数据库数据 使用真实模型服务 |

## 8 可选的监控和评测配置

### 8.1 Langfuse

基础运行无需启用。需要查看 Trace 和错误时，在后端 .env 配置项目地址和密钥。使用云端 Langfuse 时无需安装本地服务。

```dotenv
AGENT_LANGFUSE_ENABLED=true
AGENT_LANGFUSE_HOST=https://cloud.langfuse.com
AGENT_LANGFUSE_PUBLIC_KEY=LANGFUSE_PUBLIC_KEY_CHANGE_ME
AGENT_LANGFUSE_SECRET_KEY=LANGFUSE_SECRET_KEY_CHANGE_ME
AGENT_LANGFUSE_CAPTURE_CONTENT=false
AGENT_LANGFUSE_EXPERIMENTS_ENABLED=false
AGENT_LANGFUSE_COMPARISON_GROUP=local-dev
AGENT_LANGFUSE_CONTENT_MAX_CHARS=200000
```

CAPTURE_CONTENT 控制完整问题 模型输入输出及最终响应的采集。若需要完整问答实验对比，同时设置 CAPTURE_CONTENT=true 和 EXPERIMENTS_ENABLED=true，并保持 ENABLED=true。启用监控必须填写有效项目密钥。

### 8.2 测试与评测

| 变量 | 含义 |
| --- | --- |
| EVAL_DATABASE_DSN | 可选评测连接。本地可使用同一产品账号；未配置时评测入口可回退使用后端 SESSION_DSN。 |
| SM_TEST_ADMIN_DSN | 隔离测试集群的管理员连接。未配置会跳过部分数据库集成测试。 |
| SM_RUN_LIVE_JEV | 设置为 1 时显式启用真实模型联调测试。 |

需要评测控制结构时，在 smart-money 根目录由产品对象所有者执行：

```bash
.venv/bin/python -m smart_money_agent.experiment_cli setup
```

该命令不自动生成完整标准题集或执行模型评测。完整数据库集成测试要求另建隔离测试集群，当前测试对认证方式有额外要求，不能直接使用日常业务库替代。

### 8.3 配置加载规则

| 配置文件 | 负责内容 |
| --- | --- |
| data_etl/.env | ETL 连接和本地数据导入配置，从 data_etl 目录运行时读取。 |
| smart_money_agent/.env | 后端连接 鉴权 模型 RAG 和监控。标准模块入口优先读取应用目录配置。 |
| chatbot/.env.local | 前端开发服务的后端转发地址和应用密钥。 |

进程环境变量优先于配置文件。修改配置后重启对应进程。本方案不需要 smart-money 根目录 .env。所有密码和密钥仅保存在开发者自己的配置文件，不随本指南分发。

## 9 启动后端和前端

启动顺序：确认本机 PostgreSQL 已运行且本地 mock 数据已导入，然后先启动后端，再启动前端。需要两个独立终端，并保持两个进程运行。

以下完整命令以当前电脑的 `/Users/your-name/vscode` 为例。其他同学请将该路径替换为自己存放 `smart-money` 和 `chatbot` 的父目录。启动命令不会修改数据库表结构，也不会自动导入数据。

### 9.1 启动后端服务

打开终端一，执行：

```bash
cd /Users/your-name/vscode/fin-tiger-ai/backend-tiger-ai/smart_money_agent
../.venv/bin/python -m smart_money_agent
```

该命令使用 `smart-money/.venv` 虚拟环境，读取 `smart_money_agent/.env` 配置。预期看到类似 `Uvicorn running on http://127.0.0.1:8000` 的启动提示，保持此终端运行。

后端默认地址为 `http://127.0.0.1:8000`。当前标准入口固定此地址和端口，没有 `AGENT_PORT` 配置项。后端没有提供首页，直接在浏览器访问根地址返回 404 不代表服务启动失败，应通过前端的聊天请求验证业务接口。

### 9.2 启动前端服务

首次安装时，打开终端二，执行依赖安装和配置准备；已完成安装的环境直接执行后面的日常启动命令：

```bash
cd /Users/your-name/vscode/fin-tiger-ai/front-tiger-ai
npm ci
cp -n .env.example .env.local
```

编辑 `chatbot/.env.local`，填写后端地址和实际应用密钥。已有配置应保留，不用示例值覆盖：

```dotenv
CHAT_BACKEND_URL=http://127.0.0.1:8000
CHAT_API_KEY=dev-CHANGE_ME
```

`CHAT_API_KEY` 必须等于后端 `AGENT_API_KEYS` JSON 中的实际 key。例如后端为 `{"dev-example-key":"local-dev"}`，这里填写 `dev-example-key`，而不是 `local-dev` 或模型供应商密钥。

日常启动前端，在终端二执行：

```bash
cd /Users/your-name/vscode/fin-tiger-ai/front-tiger-ai
npm run dev
```

预期终端显示 Vite 的访问地址，默认是 `http://localhost:5173`；如端口被占用，请以终端实际输出为准。保持此终端运行。

### 9.3 前端重要参数

| 配置或命令 | 说明 |
| --- | --- |
| `CHAT_BACKEND_URL` | 后端根地址，不附加 `/v1/chat` |
| `CHAT_API_KEY` | 服务端转发密钥，不改成 `VITE_` 前缀变量 |
| `npm run dev -- --port 5174` | 临时更换 Vite 开发端口，默认端口为 5173 |
| `HOST` 与 `PORT` | 用于 `npm start` 的 Node 服务，默认 `127.0.0.1` 和 `5173` |
| `npm run build` 然后 `npm start` | 本地运行构建产物；Node 服务同时提供静态页面和 API 转发 |

应用请求总预算默认 45 秒，转发层超时 60 秒，浏览器超时 65 秒。只分发 `dist` 静态目录不能提供完整转发功能。

### 9.4 验证前后端联调

1. 确认终端一后端启动成功，终端二前端启动成功，没有端口占用或配置校验错误。
2. 浏览器打开前端地址 `http://localhost:5173`，确认页面加载成功。
3. 点击“新对话”，输入“最近30天，Solana上收益最好的5个交易高手是谁？”。
4. 确认页面收到后端业务响应和钱包数据，没有认证失败或 `BACKEND_UNAVAILABLE`。请求链路为浏览器同源 `/v1/chat` → 前端服务端附加 `X-API-Key` → Python 后端 → 本地数据库及按配置调用的模型。
5. 当前数据源应保持 `ETL_SOURCE_MODE=mock`、`ETL_ALLOW_LIVE_DUNE=false`，不调用 Dune。`live` 模型模式会实际调用已配置的 Jev 和 GLM；完整联调成功需要模型服务可用。
6. 如返回 `DATA_STALE` 或尚无活动快照，按第 12.2 节检查冻结状态并重新导入本地 mock 数据；已有新鲜快照时无需重复同步，更不需要重建数据库或表。默认数据有效期为 24 小时，第 12 节本地功能测试覆盖值为 72 小时。

其他同学共用本机服务时，使用同一局域网内 `http://运行前端电脑的局域网IP:5173`，端口以实际启动输出为准；他们电脑上的 `localhost` 不指向你的电脑。每人使用独立会话。网络无法连接时还需检查电脑防火墙和局域网连通性。

停止服务：分别在前后端终端按 `Ctrl+C`。修改后端配置后重启终端一的进程，修改前端配置后重启终端二的进程。监控配置沿用原值，不因上述启动和验证步骤改变。

## 10 开发检查和日常运行

### 10.1 开发检查

在 chatbot 根目录执行：

```bash
npm test
npm run build
```

在 smart-money 根目录执行：

```bash
.venv/bin/python -m pytest -q -m 'not live_jev'
.venv/bin/ruff check data_etl smart_money_agent scripts deploy tests
```

数据库测试出现 skipped 代表相应检查未执行，不能当作完整数据库验收通过。真实模型用量取决于显式启用的测试入口和模型配置。

### 10.2 日常启动顺序

| 顺序 | 操作 | 频率 |
| --- | --- | --- |
| 1 | 启动本机 PostgreSQL 服务 | 每次数据库未运行时 |
| 2 | 确认活动快照；过期则从 data_etl 目录执行导入 | 首次及快照过期时 |
| 3 | 从 smart_money_agent 目录运行后端模块 | 每次开发 |
| 4 | 从 chatbot 目录运行 npm run dev | 每次开发 |

默认数据年龄上限为 24 小时，按 UTC 零点快照截止时间计算。过期后重新运行 ETL，不需要重建数据库或表。同一天相同数据会复用已有批次；跨 UTC 日期会发布新批次。

### 10.3 安装验收清单

- [ ] PostgreSQL 服务运行，项目账号可以连接 smart_money 数据库。

- [ ] vector 扩展和 smart_money schema 已创建，项目账号拥有项目对象。

- [ ] bootstrap.py 成功，结构版本为 1，表和视图存在。

- [ ] ETL_SOURCE_MODE=mock 且 ETL_ALLOW_LIVE_DUNE=false。

- [ ] 本地 mock 数据已写库，存在 published 活动快照。

- [ ] ETL 与后端连接同一数据库，前后端 API Key 一致。

- [ ] 8000 后端和 5173 前端正常运行，页面提问有响应。

- [ ] 如开启真实模型或 Langfuse，分别确认真实调用或 Trace 可见。

## 11 常见问题和交接文件

| 现象 | 检查与处理 |
| --- | --- |
| psql 找不到或连接失败 | 确认工具在 PATH，PostgreSQL 服务已启动，账号和端口与配置一致。 |
| vector 扩展不可用 | 为正在运行的 PostgreSQL 安装匹配的 pgvector，然后由管理员启用扩展。 |
| permission denied | 检查 smart_money 数据库和 schema 的所有者。建表账号必须拥有项目对象所需权限。 |
| relation does not exist | 确认 bootstrap.py 在正确数据库成功运行，未误用其他 .env 或环境变量。 |
| 没有快照或没有钱包数据 | 确认 ETL 从 data_etl 目录读取正确配置，导入成功，活动批次已发布。 |
| DATA_STALE | 快照过期。从 data_etl 目录重新执行本地 mock 导入。 |
| ETL 拒绝发布 | 检查 ETL_SYNC_ENABLED；如果执行过评测冻结，确认是否需要通过 experiment_cli unfreeze 恢复。 |
| PROXY_NOT_CONFIGURED 或认证失败 | 检查前端 CHAT_API_KEY 与后端 AGENT_API_KEYS 的 key 完全一致，重启前端。 |
| BACKEND_UNAVAILABLE | 确认后端运行在 8000，CHAT_BACKEND_URL 正确，前端服务已重启。 |
| live 模型启动失败 | 检查两个模型的 HTTPS 地址 主机白名单 模型 ID 和密钥；按需配置代理。 |
| 启用 Langfuse 后配置校验失败 | 确认 Host 和项目 Public Key Secret Key 完整；实验还要求监控和内容采集同时开启。 |
| 修改文件后行为未变化 | 重启对应服务，并检查是否存在覆盖文件值的进程环境变量。 |

### 交接时应提供的项目内容

提供配套版本的 smart-money 和 chatbot 源码，保留依赖锁文件 数据库当前脚本 本地 mock fixtures 以及 .env.example 模板。每位开发者自行创建私有 .env，填写自己的数据库密码和应用密钥。

### 项目内核对入口

以下均为相对于项目根目录的路径，便于接收者查阅：

smart-money：scripts/bootstrap.py 与 database/current/001_schema.sql

smart-money：data_etl/README.md 与 data_etl/.env.example

smart-money：smart_money_agent/.env.example 与 src 下的 settings.py

chatbot：README.md package.json .env.example vite.config.js

## 12 同学协作功能测试配置

适用于多位同学通过页面检查正常功能。此处是已有本地开发环境的测试覆盖配置，不要用整份示例覆盖已有 `.env`。监控开关及凭据全部沿用原配置，模型、代理、RAG 模式、限流和应用密钥也保持现状。

### 12.1 测试开关

在 `smart_money_agent/.env` 中使用以下本地开发配置，修改后重启后端：

```dotenv
AGENT_ENVIRONMENT=dev
AGENT_DEMO_MODE=false
AGENT_INPUT_GUARD_ENABLED=true
AGENT_UNKNOWN_FALLBACK_ENABLED=true
AGENT_DATA_MAX_AGE_HOURS=72
```

关闭课堂演示模式，恢复正常输入防护和 Q13 固定兜底。`72` 是短期功能测试允许的数据年龄上限，单位为小时；它仅是本地覆盖值，程序及共享模板默认仍为 `24`。数据时效按快照的 UTC 零点 `as_of` 计算，放宽不会刷新已经过期的快照。

在 `data_etl/.env` 中保持：

```dotenv
ETL_SYNC_ENABLED=true
ETL_SOURCE_MODE=mock
ETL_ALLOW_LIVE_DUNE=false
```

| 配置 | 功能测试处理方式 |
| --- | --- |
| 数据库 `smart_money.eval_freeze.enabled` | 普通功能测试需要刷新数据时解除冻结，保持 `false`；它不是 `.env` 变量 |
| 所有 `AGENT_LANGFUSE_*` 和 `LANGFUSE_*` | 全部保留已有值，不因功能测试关闭实验、内容采集或 Trace |
| `AGENT_MODEL_MODE` | 沿用当前模式；验证真实 Jev 路由和 GLM 回答时使用已有可用的 `live` 配置 |
| `AGENT_RAG_OPTIMIZATION_ENABLED` | 同一轮测试统一模式，不为方便而随意设为 `false`；切换会改变检索和代表选择结果 |
| `AGENT_IP_RATE_PER_MINUTE` 与 `AGENT_PRINCIPAL_RATE_PER_MINUTE` | 先保持原值，实际遇到 `429` 后再调整；两项均为数值，不填写 `false` |

### 12.2 解除冻结并刷新本地 mock 数据

冻结只阻止 ETL 发布，不阻止正常查询；解除冻结本身也不会自动更新数据。在 `smart-money` 根目录执行：

```bash
.venv/bin/python -m smart_money_agent.experiment_cli status
.venv/bin/python -m smart_money_agent.experiment_cli unfreeze
```

以上评测控制命令默认读取 `smart_money_agent/.env`；确认其数据库与 ETL 一致。如设置了 `EVAL_DATABASE_DSN`，也必须指向本轮测试的业务数据所在库。

然后进入 `data_etl` 目录刷新本地文件数据：

```bash
../.venv/bin/python -m data_etl
```

成功应输出 `batch_id`，并存在新鲜且状态为 `published`、来源为 `mock_dune` 的活动快照。这里仍是本地 mock 数据，不访问 Dune。不要删除表、改写快照时间或关闭事实校验来绕过过期错误。

### 12.3 多人测试与恢复

- 每位同学使用独立会话，测试新场景时点击“新对话”。同一对话的连续追问保留当前会话。
- 共用后端时，数据批次与 RAG 模式统一，切换模式会影响使用该后端的所有同学。
- 共用前端转发服务时，IP 和调用主体的限流额度可能共享；当前代码默认分别为每分钟 60 和 120 次。
- 日常启动沿用第 9 节。配置修改后需重新启动后端；启动前检查终端是否有覆盖文件值的同名环境变量。
- 正式评测前将本地 `AGENT_DATA_MAX_AGE_HOURS` 恢复为 `24`，刷新数据，再使用 `experiment_cli freeze` 固定批次，并建立或校验匹配该批次的标准集。正式评测的冻结要求不作修改，不能直接复用旧批次的标准答案。

本节更新日期：2026年12月6日。
