# 数据库旧基线与历史验证归档（2026-10-30）

**历史归档，不用于当前应用安装。** 本文完整保留原设计19.1—19.5，含已取消的LangGraph/checkpoint安装步骤与2026-10-28验证记录，仅供数据迁移和历史核对。命令中的相对路径按仓库根目录解释，请勿用于初始化当前应用。

当前应用采用LangChain Core SingleAgent，安装只使用 `database/current/` 和独立 `scripts/bootstrap.py`，请阅读[当前设计第19节](../design.md#section-19)与[项目说明](../../README.md)。本归档的旧结构为12张业务表＋1张评测表；当前结构为7张业务表＋4张评测表，不能混用。迁移约束见[实施参考](../database_evaluation_reference.md#migration)。

<a id="section-19-1"></a>

### 19.1 文件

|文件|用途|
|---|---|
|001_schema.sql|首次安装：pgvector、3个Schema、3个Domain、13张业务/评测表、主外键/CHECK/生成指标/索引|
|002_roles.sql|可重复的NOLOGIN最小权限组；不创建密码或LOGIN|
|003_checkpoint_grants.sql|框架setup创建四张内部表后，给checkpoint运行角色授权|
|004_seed_evaluation.sql|从指定已发布batch生成Q9评测真值任务，冻结版本|
|queries/rank_wallets.sql|旧基线榜单/筛选；新版Q1/Q2复用窗口参数，Q9继续筛选|
|queries/trending_tokens.sql|历史热门买入查询；新版九问取消，不纳入目标部署|
|queries/compare_groups.sql|历史标签组比较；新版Q3改为同钱包双窗口读取，需新模板|
|queries/similar_wallets.sql|Q4/Q5先过滤后精确KNN|
|queries/token_buyers.sql|历史代币买家查询；新版Q6改为来源候选盈利排序，需新模板|
|queries/wallet_evaluate.sql|旧指标/标签读取；新版Q7/Q8输出契约需同步|
|queries/bm25_wallets.sql|同过滤集合真正BM25|
|queries/fuse_candidates.sql|SQL可信度加权RRF融合|
|tests/fixtures.sql|隔离库合成账本；不用于生产初始化|
|tests/build_query_smoke.py|将上述8份模板生成可执行SQL验证，测试事务结束ROLLBACK|
|generate_dictionary.py|从逐字段DDL注释生成docs/database_dictionary.md|

<a id="section-19-2"></a>

### 19.2 安装顺序

要求PostgreSQL 16+、pgvector 0.8+。服务器必须已安装扩展文件；001只执行CREATE EXTENSION，不下载安装依赖。业务与框架表均在专用数据库；DDL使用迁移身份，应用运行身份不具备DDL权限。

```bash
psql "$MIGRATION_DSN" -v ON_ERROR_STOP=1 -f database/001_schema.sql
psql "$MIGRATION_DSN" -v ON_ERROR_STOP=1 -f database/002_roles.sql
```

001为一次性迁移，不依赖IF NOT EXISTS掩盖表结构不一致；以迁移工具记录版本，勿对已有Schema重复执行。002需要CREATEROLE。生产LOGIN和密码由部署系统创建并分别授予sm_reader / sm_etl / sm_session / sm_checkpoint / sm_eval权限组，不要将五组绑定同一个在线账号。

接着使用已锁定版本的`langgraph-checkpoint-postgres`，以专用迁移连接（autocommit=true、row_factory=dict_row、search_path=agent_checkpoint）执行`await AsyncPostgresSaver(connection).setup()`。不要在普通事务内执行setup；框架迁移可能包含并发索引。四张内部表由框架创建，不在本仓库手写DDL。

```bash
psql "$MIGRATION_DSN" -v ON_ERROR_STOP=1 -f database/003_checkpoint_grants.sql
```

运行时checkpoint池采用同一search_path及专用账号，不执行setup；所有池连接显式设UTC。004需已有published batch：

```bash
psql "$EVALUATION_DSN" -v ON_ERROR_STOP=1 \
  -v batch_id="已发布的UUID" -v run_version="regression-v1" \
  -f database/004_seed_evaluation.sql
```

004在同run_version重跑会触发唯一约束，故意保留旧运行；新回归使用新run_version。没有匹配published batch时插入0行，runner必须判定失败，不能宣称创建成功。执行前将app/prompt/model真实版本写入任务，pending不能作为正式评测版本。

<a id="section-19-3"></a>

### 19.3 应用模板使用

queries内的`%(name)s`是psycopg参数绑定占位符，不可用Python字符串格式化，也不能直接作为psql脚本执行。示意：

```python
await cursor.execute(sql_template, validated_parameters)
```

同请求先读取active_snapshot与published批次并固定batch_id，后续所有模板使用相同batch，不各自读取latest。SQL连接只读、查询超时3秒、输出上限；工具入口校验窗口/阈值/limit，不能把原始SQL作为工具参数。

向量模板输出候选距离；BM25与融合模板分别调用，最终响应映射重新附上候选的cosine_distance/similarity。标签和eligible跨表语义由ETL发布门禁保证。以下仍属旧模板使用说明；新方案的Dune聚合查询、发布门禁和应用工具代码属于后续两套子系统实现，本目录不声称已实现完整ETL。

<a id="section-19-4"></a>

### 19.4 复验方法

先在隔离测试库安装001/002；不需要真实Dune数据或LLM。生成的文件包含合成数据、8份模板查询和断言，最终回滚全部fixture与临时视图。

```bash
python3 database/tests/build_query_smoke.py /tmp/smart-money-query-smoke.sql
psql "$TEST_DSN" -v ON_ERROR_STOP=1 -f /tmp/smart-money-query-smoke.sql
python3 database/generate_dictionary.py
```

<a id="section-19-5"></a>

### 19.5 本次验证结果（2026-10-28）

在全新临时数据库中使用PostgreSQL 16.14、pgvector 0.8.4完成：

- 最终版001/002完整执行成功，13张业务/评测表与相关约束/索引创建成功。
- 8份业务查询模板全部在合成数据上执行成功。
- 断言通过：PnL扣Gas；ROI正常与零本金；零收益平仓剔除；无胜率样本NULL；Q9严格大于60%；eligible过滤；多标签买入不重复计数；隔离交易排除；精确买家集合；相似目标排除与可信过滤；余弦相似度；BM25和RRF；30D/180D分离；只读/会话/checkpoint权限隔离；零向量、非法地址与NaN拒绝；004生成两条正确筛选结果的真值。
- 所有测试仅使用合成数据并在结束时ROLLBACK，未接触生产数据库；临时数据库服务验证后停止。

未验证项：003需要实际LangGraph setup后联测；真实Dune字段/FIFO完整性、模型JSON能力、LangGraph async恢复、FastGPT/同步JSON、端到端负载与图形实际渲染尚未运行。这些不影响上述SQL执行结果，也不能由SQL单测替代。图表已提供Mermaid/PlantUML源码；正式交付平台需支持对应渲染。

内容不构成任何投资建议。
