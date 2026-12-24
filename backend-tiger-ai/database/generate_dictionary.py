"""从可执行DDL中的逐字段注释生成字段字典，避免文档/脚本漂移。"""
from pathlib import Path
import re
root = Path(__file__).resolve().parent
sql = (root/'001_schema.sql').read_text()
sections = ['''# 数据库完整字段字典

此文件由 `database/generate_dictionary.py` 根据001_schema.sql生成业务/评测字段定义。类型、默认值、非空、生成表达式均保留；表级复合主键/外键/CHECK见每表后的约束及[建表脚本](../database/001_schema.sql)。所有时间字段timestamptz，连接统一SET TIME ZONE UTC；金额JSON序列化为十进制字符串。

## 通用类型

- business.solana_address：varchar(44)，base58字符集及长度32..44；应用补充解码32字节检查。
- business.finite_amount：numeric(38,12)，拒绝NaN/Infinity；具体非负约束按字段定义。
- business.unit_ratio：numeric(12,9)，范围[0,1]。
- vector(16)：pgvector固定16维；维度变更需新特征版本及迁移，不直接混用。
- JSONB只做基本对象/数组CHECK；完整JSON内容由应用JSON Schema和ETL发布门禁验证。
''']
for name, body in re.findall(r'CREATE TABLE ([\w.]+) \(\n(.*?)\n\);', sql, re.S):
    sections += [f'## {name}', '|字段|完整列定义（含类型、默认值与约束）|含义|','|---|---|---|']
    constraints=[]
    for line in body.splitlines():
        line=line.strip()
        if not line: continue
        definition, _, comment = line.partition('--')
        definition=definition.rstrip().rstrip(',')
        if comment:
            field, rest=definition.split(' ',1)
            sections.append(f'|{field}|`{rest}`|{comment.strip()}|')
        else: constraints.append(definition)
    if constraints: sections += ['', '表级约束：', '```sql', '\n'.join(constraints), '```']
    sections.append('')
sections += ['''## agent_checkpoint 自动表：逻辑字段说明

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
''']
(root.parent/'docs/database_dictionary.md').write_text('\n'.join(sections))
