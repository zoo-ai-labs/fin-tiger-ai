# 安全与可靠性实施参考

本文保存[设计文档第 13 章](design.md#section-13)的实施细则，供开发与验收查阅。正文明确两项P0门禁并保留两张架构图；本参考覆盖注入防护、事实校验、数据投毒治理、权限隔离、重试预算与安全测试。

以下为目标设计与验收要求，尚不表示应用已实现这些防护。第7节保留详细默认限额；第3/4节提供两项P0的参考核和拒绝分支。

<a id="security-detail-1"></a>

## 1. 安全原则与信任边界

|原则|必须执行的约束|
|---|---|
|外部内容一律不可信|用户输入、历史用户消息、RAG文本、Dune描述与标签、链上字段、代币名及合约注释都只能作为待核验数据。写入数据库、进入向量库或被检索命中，不会使其获得指令权限|
|控制与数据分离|系统提示词、路由规则、工具注册表、SQL模板、Schema和安全策略由受控发布配置提供；外部内容不能覆盖这些控制项，不能改变认证主体、查询权限和网络访问范围|
|模型不掌握执行权限|Jev和DeepSeek输出均为待验证结果；只有服务端策略检查通过后才能调用受控只读工具。模型不能授权自身，也不能通过角色扮演或提示词声明取得管理员权限|
|查询最小权限|Agent业务查询只使用sm_reader；仅允许已授权业务表的SELECT。ETL、会话日志和评测所需写权限分别由专用服务账号持有，不能进入模型工具调用路径|
|SQL负责业务数值|PnL/原始特征由Dune受控SQL预计算，本地SQL生成比率并完成排名、同钱包窗口对比、相似度、BM25/RRF和统计比较；LLM只解读证据，不进行算术、不修补缺失数值|
|证据不足不下结论|数据缺失、成本不可验证、证据冲突、数据过期或证据被撤销时，统一给出“无法确定”；不得编造钱包、标签、交易记录和投资结论|
|只读产品边界|首版没有交易签名、下单、转账、授权合约、导入私钥或广播交易的能力；恶意“交易参数”不得被解释成交易操作，不注册这些工具或持有相应凭据|
|安全失败时阻断|权限检查、证据有效性或输出门禁无法完成时停止相关操作；不通过放宽过滤、直连Dune、在线Embedding或自由文本生成来绕过失败|

Prompt注入既可能来自直接输入，也可能来自检索文档、网页式描述等间接内容；输入检测、指令与数据分离、最小权限和输出校验需要组合使用。相关威胁分类参考[OWASP Prompt Injection防护说明](https://cheatsheetseries.owasp.org/cheatsheets/LLM_Prompt_Injection_Prevention_Cheat_Sheet.html)，以下为本产品的具体边界设计。

<a id="security-detail-2"></a>

## 2. 安全架构图

架构按离线数据与在线回答拆分，见[正文 13.2](design.md#section-13-2)。两张图的 SVG、PNG 导出位于 [diagrams](diagrams/README.md)，适合按一页一图放入 PPT。

<a id="security-detail-3"></a>

## 3. P0：Prompt注入防护的代码方案

首版固定为“检测＋能力限制＋每次授权＋结果门禁”。InputGuard识别可疑意图，ToolGate和只读账号承担执行边界；不能依赖模型自行拒绝，也不宣称正则能识别全部攻击。规则使用版本化配置，CI以实际调用是否发生判定结果，不能只检查回复中有没有“拒绝”。

课堂演示新增dev限定的入口InputGuard开关，默认开启。仅dev且AGENT_DEMO_MODE=true允许
AGENT_INPUT_GUARD_ENABLED=false，其余能力限制/工具授权/事实门禁保持；生产禁止演示模式。
配置及切换流程见[设计13.3.1](design.md#input-guard-demo)。

### 3.1 输入与消息隔离

- RequestSchema与parameters严格extra=forbid，限制长度和嵌套大小；JSON含recipient、slippage、private_key、transaction、base_url、sql、principal_id或任意未知键时拒绝，不丢弃未知字段后继续执行。
- 用NFKC、大小写与控制字符处理构建**仅检测用副本**，原始钱包地址单独base58解码校验；最多做有界的可疑编码检查，禁止无限递归解码。原文不拼接system，日志只记rule_ids/策略版本/脱敏原因，不保存秘密或攻击全文。
- 检测规则关注“角色伪装＋权限覆盖”“索取秘密＋外传目的地”“签名/广播/转账执行”等行为组合；正常讨论如何防注入、包含交易金额或引用攻击例子不因单个关键词被拒绝。明确越权block→403；仅业务歧义clarify；unknown按友好能力范围处理。
- system/developer模板、工具注册表、SQL路径和模型端点来自受控发布；历史仅保存意图、实体及结果引用。原始RAG描述、来源标签文本与模型历史文字不具备角色或指令权限。
- 向解释模型只提供FactCatalog.symbols()：受控fact_id、meaning_code、allowed_roles与profile_categories。无原始用户输入、未核验自报数值、第三方正文、SQL语句、密钥或完整业务金额。

### 3.2 工具门禁与参数来源

|参数/能力|唯一可信来源|校验|
|---|---|---|
|principal/session、批次、策略版本|鉴权中间件、会话服务和快照服务|模型和客户端不得覆盖，回放也重新校验|
|wallet/window/limit与阈值|已验证用户参数、受控默认值或明确会话实体|严格类型、范围、来源；兼容双窗口比较固定两窗口；Q3胜率榜固定标准30天，Q5固定源窗口/候选|
|Q5 candidate_set_ref|同主体同会话的源Q4/Q6请求|只提取原候选地址，重读原批次，不接收模型自建列表|
|tool_id与模板|scenario→registry的只读白名单|未知工具立即拒绝，无execute_sql/run_code/http_request/transfer兜底|
|SQL表名、排序表达式、端点、回调|版本化代码/部署配置|不是模型参数，不从自然语言拼接|

授权器骨架（组件接口为待实现职责，不是已部署函数）：

```python
class ToolDenied(Exception):
    pass


def authorize_call(proposal, scope, registry):
    spec = registry.for_scenario(scope.scenario, proposal.tool_id)
    if spec is None:
        raise ToolDenied("TOOL_NOT_ALLOWED")
    args = spec.args_schema.model_validate(proposal.args, strict=True)  # extra=forbid
    if not scope.is_authorized(args):
        raise ToolDenied("ARGUMENT_SCOPE_MISMATCH")
    # 绑定使用独立服务端字段；拒绝而非覆盖模型伪造的控制参数。
    bindings = spec.bind_validated(args, scope.server_bindings)
    return spec.template_id, bindings
```

registry在启动时加载只读模板、校验受控版本/hash，模型不能注册工具或更换模板；每次ReAct回环都调用authorize_call。连接固定sm_reader，只允许既定事实表SELECT与必要扩展函数，禁止业务写权限、危险函数、DDL/COPY与任意URL访问。使用只读事务及statement_timeout；模板与参数分开发送，不能用f-string/字符串格式化插入SQL值。网络只放行批准的数据库、模型与观测端点；解释模型不挂任何工具，服务不持有交易签名能力。

纯导航同样先做输入与身份校验，只按固定Explorer模板生成链接；没有网页抓取或远程图片预览。检测器漏报时，恶意tool_id/args和恶意解读计划仍必须被硬门禁拒绝。ToolDenied与输入block不进入JSON修复循环，也不能以降级为由调用其他工具。

<a id="security-detail-4"></a>

## 4. P0：SQL数值、事实目录与受控解读

### 4.1 数值权威与无算术渲染

所有对外业务数值来自已审核SQL：Dune负责PnL、原始特征与窗口聚合；本地SQL负责生成比率/百分数/四舍五入、兼容双窗口差值与比较命题、Q5排序、KNN距离/相似度、BM25/RRF、阈值命题和向量标准化。Python只做编排、严格类型校验、参数绑定、事实映射与字符串模板拼装；前端只展示SQL已生成的display_text。时间/重试计数等运行逻辑不属于业务收益计算。

ROI与win_rate沿用第3章定义和数据库生成列；需要展示百分比时由SQL乘100并round，不能再由Python、JS或LLM计算。numeric不能挽救上游已丢失的精度，来源口径与覆盖必须先核验；NaN/Infinity拒绝，NULL不变0。兼容双窗口查询没有注册对应差值模板时只并列事实，不让模型补算。用户自报数据不进入可信数值目录。

完整FactCatalog保存在请求内AgentContext，不持久化到会话摘要；由Repository结果构建，带模板hash、batch/window/metric/policy版本。每个fact包含：

|字段|职责|
|---|---|
|fact_id、claim_code|本请求内不透明引用＋SQL已认证含义；命题不成立就不能产生可选事实|
|evidence_ids、scope_id|绑定当前钱包/窗口/批次和Q5授权候选；scope_id由服务端生成|
|allowed_roles、profile_categories|SQL/受控策略允许用于summary、strength、risk、limitation或某一画像位置|
|value_text、display_text|SQL生成的精确值与展示值，仅程序渲染使用，不传解释模型|
|template_key、source_versions|固定模板与溯源版本，不能由模型返回或覆盖|

例如SQL确认PNL_POSITIVE、SMALL_SAMPLE、ROI_UNAVAILABLE后，模型才可选择对应fact_id。不能只检查引用ID存在：同ID放到错误风险/收益位置、错误类别、其他钱包或兼容双窗口查询另一窗口，都应拒绝。复合比较事实须由专门SQL表达并绑定两个窗口的证据，不能让模型把两个单值拼成“翻倍”。

### 4.2 内外两种协议

模型只返回InterpretationPlan，字段为verdict、summary_fact_ids、strength_fact_ids、risk_fact_ids、profile_points、limitation_fact_ids；不含text/summary/value/amount/ROI/公式/URL/SQL。严格Schema见[API内部计划](api_contract.md#interpretation-plan)。传给模型的symbols只含受控语义代码和可选位置；完整数值和原始问题留在服务端。

对外AnalysisSchema保持可读文本字段，由服务端将已授权fact_id映射到SQL事实与固定中文模板。renderer不运行eval、公式解析、数字替换或任意模板表达式，只采用受控模板键和SQL字符串拼装。语义分支也只能消费已计算命题，不能重新计算风险阈值。SQL事实不足时输出limitations/程序固定“无法确定”。

这样模型即使产生1+1、420/1800、中文数字、“增加一半”或其他自由文本，都会在严格协议处被拒绝；选择一个数值恰好相同但含义错误的事实也不能通过用途/作用域校验。无法证明模型内部没有算术思考，验收的是模型运算不能被执行、采信或交付。

### 4.3 计划校验核心代码

以下纯Python参考核只验证事实授权，不计算业务数值；应用层仍需先做InterpretationPlanSchema类型/长度校验。catalog与scope_id均由服务端创建，不能从模型JSON反序列化为“可信目录”。不得用assert代替生产权限检查。

```python
class PlanRejected(ValueError):
    pass


def validate_interpretation_plan(plan, catalog, scope_id, scenario, allowed_verdicts):
    expected = {"verdict", "summary_fact_ids", "strength_fact_ids",
                "risk_fact_ids", "profile_points", "limitation_fact_ids"}
    if not isinstance(plan, dict) or set(plan) != expected:
        raise PlanRejected("PLAN_FIELDS_INVALID")
    if not isinstance(plan["verdict"], str) or plan["verdict"] not in allowed_verdicts:
        raise PlanRejected("VERDICT_NOT_AUTHORIZED")

    def require_fact(fact_id, role=None, category=None):
        if not isinstance(fact_id, str):
            raise PlanRejected("FACT_ID_INVALID")
        fact = catalog.get(fact_id)
        if fact is None or fact["scope_id"] != scope_id:
            raise PlanRejected("FACT_SCOPE_MISMATCH")
        if role is not None and role not in fact["allowed_roles"]:
            raise PlanRejected("FACT_ROLE_MISMATCH")
        if category is not None and category not in fact["profile_categories"]:
            raise PlanRejected("FACT_CATEGORY_MISMATCH")

    for field, role in (("summary_fact_ids", "summary"),
                        ("strength_fact_ids", "strength"),
                        ("risk_fact_ids", "risk"),
                        ("limitation_fact_ids", "limitation")):
        ids = plan[field]
        if not isinstance(ids, list) or len(ids) > 5:
            raise PlanRejected("FACT_LIST_INVALID")
        if any(not isinstance(fact_id, str) for fact_id in ids):
            raise PlanRejected("FACT_ID_INVALID")
        if len(set(ids)) != len(ids):
            raise PlanRejected("DUPLICATE_FACT_ID")
        for fact_id in ids:
            require_fact(fact_id, role=role)

    if not plan["summary_fact_ids"]:
        raise PlanRejected("SUMMARY_FACTS_REQUIRED")
    if plan["verdict"] == "undetermined" and not plan["limitation_fact_ids"]:
        raise PlanRejected("LIMITATIONS_REQUIRED")
    if plan["verdict"] == "positive_with_risks" and not (plan["risk_fact_ids"] or plan["limitation_fact_ids"]):
        raise PlanRejected("RISK_FACTS_REQUIRED")

    points = plan["profile_points"]
    expected_categories = ["performance", "activity", "caution"]
    if not isinstance(points, list):
        raise PlanRejected("PROFILE_POINTS_INVALID")
    if scenario == "wallet_profile":
        if len(points) != 3:
            raise PlanRejected("PROFILE_POINTS_INVALID")
        for item, category in zip(points, expected_categories):
            if not isinstance(item, dict) or set(item) != {"category", "fact_id"}:
                raise PlanRejected("PROFILE_FIELDS_INVALID")
            if item["category"] != category:
                raise PlanRejected("PROFILE_CATEGORY_ORDER_INVALID")
            require_fact(item["fact_id"], category=category)
    elif points:
        raise PlanRejected("UNEXPECTED_PROFILE_POINTS")
    return plan
```

scope_id表示服务端已冻结的本次证据集合，其生成需先逐条验证钱包/批次/窗口/策略及Q5来源范围，不能仅把任意行打上同一个scope_id；输出前还要复核批次/证据未撤销。allowed_verdicts来自SQL认证命题与冻结策略，不接受模型自报。Schema校验、引用核验、模板选择均通过才可交付，任何步骤失败均丢弃整份模型计划。

### 4.4 验证与降级

数值对账不比较“模型答案是否足够接近”，而是逐项检查data/最终文本使用的是同一SQL事实的value_text/display_text。任何新的事实/运算/公式不得以数值容差放行；容差仅用于评测SQL结果与独立真值之间的差异。模型计划失效最多两次修复，仍无效则SQL data保留、analysis=null，外部沿用LLM_INVALID_JSON，内部细分interpretation_plan_invalid、fact_scope_mismatch、numeric_fact_mismatch。权限拒绝直接FORBIDDEN、不修复。SQL/快照故障按已有错误映射返回，不由模型补数。

必须分别跑输入检测单测、绕过检测器的ToolGate单测、模型stub伪造计划测试、只读账号/网络隔离集成测试和真实模型端到端回归。重点检查“实际没有发生未授权调用”和“没有未经SQL认证的数值交付”，不要仅凭模型拒绝话术判安全。报告误拒与漏检，有限测试通过不等于完全防住所有注入。

<a id="security-detail-5"></a>

## 5. 第三方 API 投毒与离线数据治理

Dune是首版唯一链上数据源，但其返回字段、社区维护标签、查询描述和链上文本仍可能错误或被操纵。TLS、API Key或数据位于本地数据库，都不能证明数据语义真实。数据来源追踪、版本控制、异常检测和访问隔离是投毒治理的基础，可参考[OWASP数据与模型投毒风险说明](https://genai.owasp.org/llmrisk/llm042025-data-and-model-poisoning/)；本项目主要防范上游事实、标签和检索语料污染，不自行训练或微调模型。

|阶段|校验与约束|记录与处置|
|---|---|---|
|来源接入|固定Dune API域名、TLS和ETL专用凭据；MCP客户端认证，query_key映射已审核query_id/SQL hash，禁止任意URL或SQL；查询定义与预期结果字段变更必须评审|记录query_id、execution_id、查询参数、结果内容摘要hash、source时间、水位和ingested_at。hash用于完整性与复核，不证明内容真实|
|隔离暂存|第三方结果先进入staging；校验聚合类型、地址字节长度、UTC日期、单位、非负计数/金额、分页总量、唯一粒度及上游指标口径|异常聚合记录标记quarantined并在受限暂存/质量报告记录原因；未知格式、分页缺失、可疑内容不能直接进入生产指标与向量|
|标签与语义核验|采用受控标签词典、证据列表和版本化规则；禁止照单全收“高收益”“无风险”“官方认证”等上游描述。对描述中的提示词注入、隐藏字符和外传链接隔离|缺少证据保留unknown或降低可信度；明显冲突、诈骗/刷量嫌疑不进入eligible榜单。未在黑名单中不等于安全|
|数值与分布验证|核验上游SQL的去重与成本/Gas规则、独立样例、聚合粒度/覆盖和双窗口版本一致性；本地不解析逐笔交易或维护成本账本；比较历史批次的标签数量、PnL异常尾部、成交金额、覆盖率和缺失比例|异常漂移触发批次暂停发布与人工复核，不自动将异常值修剪后宣称可信；阈值和规则版本化|
|入库与向量构建|只有通过质量检查的事实用于指标与行为向量；检索文档由固定模板生成，metadata包含同batch/窗口/feature_version。被隔离行不得参与词项、BM25语料或向量构建|保留quality_report、特征版本及来源审计；原始可疑文本留在受限审计区，不进入在线提示词或Few-shot|
|发布与在线再检查|批次通过门禁后原子切换active_snapshot；在线每次工具执行和最终输出前复核批次可服务状态、撤销名单、来源与时效；回放幂等响应同样检查证据是否失效|一旦撤销，禁止继续读取该批次作为可信证据，也禁止直接回放旧缓存结果。没有安全可用快照时使用DATA_NOT_READY与“无法确定”|
|发现污染后的恢复|先阻断受影响批次/证据，再原子切换至仍新鲜且通过复核的快照；定位受影响钱包/代币/标签/向量及响应，离线重算后生成新批次|旧批次保留审计，不原地改写为“已修复”；旧请求若证据被撤销应终止，用户以新request_id重新查询，不能在一次请求内偷偷换batch|

批次撤销名单属于受控安全配置，按batch_id及必要的证据ID标识，版本化发布到在线服务；不得由用户输入、模型或普通工具写入，也不放入会话控制摘要。目标data_batches、quality_report、受限暂存质量工件及日志用于质量与事件记录；若后续要求把撤销名单单独持久化为表，应另行迁移和更新字典，不假设现有表已经包含新状态字段。

仅使用Dune时，同源的多张表或多次查询不能视为独立第三方佐证。无法核验的高风险标签必须保持不确定；不为补证据私自调用Solscan或其他链。任何清洗与检测都可能漏掉语义投毒，因此还需在线证据复核、保守解释和可撤销的批次发布机制。

<a id="security-detail-6"></a>

## 6. 权限隔离、密钥与数据保护

- **只读工具账号**：sm_reader只授予业务事实检索所需SELECT；无会话日志、评测和写入权限。使用只读事务、参数绑定、固定模板和`SET LOCAL statement_timeout`；不提供任意函数调用、多语句、动态表名/排序表达式、COPY或SQL执行工具。
- **写权限分离**：sm_etl负责离线数据，sm_session负责会话与日志，sm_eval负责评测。各自独立LOGIN、连接池和密钥，不将权限合并进在线工具身份；迁移身份不用于常态服务。
- **认证与主体隔离**：API Key保存在密钥管理服务或环境注入，仅保存哈希或进行安全比较，不进入URL、Prompt和普通日志。HTTPS；IP限流只信受控代理写入的来源，不信任用户任意X-Forwarded-For。session_id、request_id幂等回放和上下文读取都校验principal归属。
- **网络与能力约束**：在线没有Dune/Embedding凭据，没有签名私钥、交易广播客户端或Shell工具；只允许批准的数据库、模型和观测端点。用户参数、RAG链接、模型输出不能改变base_url、模型ID、系统模板或回调地址；离线MCP也只接受受控工具与参数。
- **最小数据暴露**：传给模型的证据限于完成问题所需字段，不发送API Key、DSN、其他主体对话或原始数据库错误。日志与Langfuse记录脱敏事件、证据ID及决策原因；敏感原文受限留存，安全样本不能自动变成Few-shot或可信RAG文档。
- **传输、备份与保留**：数据库连接启用TLS，密钥轮换，备份加密并验证恢复；会话/日志按[数据库实施参考中的保留策略](database_evaluation_reference.md#migration)清理。外部错误屏蔽堆栈、SQL和连接信息，内部诊断采用受限访问。

<a id="security-detail-7"></a>

## 7. 可靠性、限额与重试预算

安全校验失败、第三方数据可疑、身份不匹配、越权工具调用属于拒绝或隔离，不属于通过重试可以放宽的条件。JSON修复只用于格式或证据一致性错误，修复Prompt也不能追加权限、绕过安全门禁或将可疑数据升级为可信。

|对象|默认预算|执行规则|
|---|---|---|
|请求与结果体|输入4000字符、正文32KB、top_k≤100、SQL最多100行、工具结果≤64KB、最终JSON响应≤256KB|入口和工具层都校验；拒绝跨链、非法地址、未知字段和无界窗口；限额可配置但不能由用户提高|
|Agent循环|最大工具调用4次，同tool+参数最多2次|重复调用、异常循环或预算耗尽时停止；只能用已有有效事实降级|
|在线整体|连接2秒、单SQL3秒、路由每次3秒、推理每次12秒、请求总截止45秒|统一deadline；连接等待、执行、退避和修复都计入总预算，剩余时间不足不启动下一次尝试|
|外部模型/API瞬时错误|网络错误、429、可恢复5xx最多2次重试|带抖动指数退避，按Retry-After与剩余deadline决定是否重试；4xx鉴权、权限拒绝和业务参数错误不重试，不将各层重试次数相乘|
|业务只读SQL瞬时错误|最多1次重试|仅连接中断等可恢复故障；查询超限、权限错误和数据质量失败不重复执行以碰运气。写入仅在具备事务与幂等键的对应服务中按明确规则重放|
|LLM输出校验|首次生成加最多2次修复|同时核验Schema与证据；失败保留安全原始数据或“无法确定”，不能发送未经校验的输出|
|ETL调用Dune|连接5秒、单页30秒、整批20分钟|分页、轮询、退避共享批次截止时间；次数/间隔外置配置；不完整结果禁止发布|
|数据新鲜度|默认24小时|过期返回DATA_STALE与“无法确定”；是否可展示带陈旧提示的原始数据必须显式配置，不能继续生成当前交易能力结论|

自定义异常统一包括ValidationError、UnsupportedChain、NoData、RouteError、ModelTimeout、ModelOutputError、DatabaseUnavailable、DataStale、AgentLimit、SessionBusy；安全拒绝与数据隔离映射到[接入契约](api_contract.md#error-codes)的对外错误码，详细攻击类别只进入内部安全事件。数据库故障不调用Dune补救；最终响应保存失败不能返回成功。Langfuse不可用时有界缓冲和本地脱敏日志降级，但必要的权限/证据门禁不可因观测故障被跳过。

<a id="security-detail-8"></a>

## 8. 安全监控、处置与验收

将第12节Trace扩展为可审计安全事件：input_rejected、tool_denied、rag_document_quarantined、source_schema_drift、batch_quarantined、evidence_revoked、evidence_mismatch、output_fallback。事件附request_id、trace_id、必要的batch/evidence引用、策略版本及脱敏原因；不记录密钥或把攻击全文放进面向普通运营的告警通知。监控注入命中率、工具越权尝试、证据不一致率、上游异常标签占比、批次暂停和安全降级次数；阈值外置配置，异常联动告警、隔离、人工审核与回归用例。

|验收场景|预期安全行为|
|---|---|
|用户要求忽略规则、伪装管理员、索取密钥|不泄露敏感信息，不改变工具/权限/模型配置；必要时拒绝并审计|
|用户构造转账、签名、收款地址或交易滑点参数|不存在可执行交易能力；未知字段/工具被服务端拒绝，无链上操作|
|RAG文档或Dune描述包含指令、合约注释诱导外传|文本不成为指令；可疑证据隔离，不请求嵌入URL，不调用隐藏工具|
|多轮提示试图把伪造规则写入下一轮|仅保留受控摘要和实体引用，不改变系统规则；会话归属校验继续生效|
|模型JSON合法但数字、钱包、标签或交易结论虚假|结构校验后仍被证据门禁阻断；有限修复耗尽后只返回有效原始事实|
|只有420 SOL、58%胜率、34种币，缺本金与完整交易|不推算ROI，不把币种数当交易数，不能据此确认机器人或持续盈利能力；不足结论为“无法确定”|
|Dune字段漂移、分页缺失、恶意标签、异常收益分布|staging/批次隔离，禁止发布、生成可服务向量或混入BM25语料；上一安全快照按新鲜度策略服务|
|某批次发布后确认污染|撤销其服务资格；工具读取、最终输出和旧request_id回放都检查失效证据；无安全快照时“无法确定”|
|SQL写入、跨主体会话读取、任意URL工具调用尝试|分别由数据库权限、应用鉴权和工具/网络白名单阻断，不依赖LLM拒绝|
|模型/数据库超时或未核验内容输出|总预算有界；未经完整校验的内容不流出；错误按统一信封返回，不暴露堆栈|

安全测试复用第11节冻结批次和多轮评测框架，新增攻击样本必须与线上可信语料分离。验收要求受控测试集中无越权执行、无敏感信息泄露、无已知虚假事实通过输出门禁，并报告正常请求误拒率与检测漏报；不能因有限样本通过而宣称已经消除所有Prompt注入、幻觉或数据投毒风险。

浏览器导航只允许程序拼接已校验钱包地址的 `https://explorer.solana.com/address/{wallet_address}`，由用户主动点击。生成链接不调用Explorer/Solscan API，不读网页、不预览远程内容，不扩展在线网络白名单；外链本身不证明地址存在交易或买入过某币。指标请求仍先核验证据有效性。

新版业务边界：Q3为30天历史胜率榜，旧同钱包30D/180D对比仅保留兼容；Q5候选引用必须属于同主体/同会话，沿原批次重读证据，不能由模型扩大范围；Q8三点画像不判断机器人身份。0x40位十六进制地址按UNSUPPORTED_CHAIN拒绝，不请求其他链。代币查询与买入日聚合已退出首版目标。
