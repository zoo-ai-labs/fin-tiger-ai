# 核心接口接入契约

本文承接[设计文档第 14 章](design.md#section-14)的字段与校验细节。首版使用同步 JSON：对外业务入口为 `POST /v1/chat`，部署探针使用内部 `GET /health/ready`。下列 Schema 是实现契约，模型输出结构属于服务内部校验，不是独立 HTTP 接口。

本契约为待实现设计，尚不表示已有可调用服务。所有对象拒绝额外字段，所有终态响应由程序附带免责声明；认证主体由服务端解析，客户端不能指定权限、模型、SQL 或数据批次。

- [请求字段与校验](#chat-request)
- [完整响应与场景数据](#chat-response)
- [模型内部解读计划](#interpretation-plan)
- [对外AnalysisSchema](#analysis-schema)
- [错误码](#error-codes)
- [内部就绪探测](#readiness)

<a id="chat-request"></a>

## 1. POST /v1/chat

请求头：`Content-Type: application/json`、`X-API-Key: <secret>`；响应为 `application/json`。API Key由FastGPT服务端保存，不能下发浏览器。HTTPS网关验证Key并解析principal，服务端复核权限；IP+principal双桶限流默认60/min和120/min、突发桶20；多副本共享网关限流存储。

```json
{
  "request_id": "28ad21a1-4cd0-40ef-96fa-cc4ab6a075c6",
  "session_id": "78c35b51-e6e9-40b7-a8ec-c3b8d2116d40",
  "message": "最近30天Solana上收益最好的5个交易高手是谁？",
  "chain": "solana",
  "parameters": {"window_days": 30, "limit": 5}
}
```

|字段|类型/默认|校验与语义|
|---|---|---|
|request_id|UUID，必填|请求幂等键；同ID同请求体回放，异内容409；主体归属必须一致|
|session_id|UUID，必填|前端会话UUID；绑定API主体；已存在时校验所有者与有效期|
|message|string，必填|去首尾空白后1..4000字符；全请求体≤32KB|
|chain|enum，默认solana|只能solana；正文明确其他链仍拒绝|
|parameters|object，可选|仅下表字段；未填由受控场景默认值补充，来源写入meta|

parameters允许：`wallet_address`（base58解码32字节）；`window_days`（30/180）；`limit`（1..100，Q1/Q2榜单默认5，Q4/Q5相似最多5，Q6代表最多3，Q9默认10；兼容盈利排序数量由来源结果确定）；`min_pnl`（有限十进制字符串，可空）；`min_win_rate`（有限十进制字符串[0,1]，可空）；`min_trades`（整数≥0）。客户端不能指定SQL、模型、prompt、batch_id或principal。显式参数与自然语言冲突时返回needs_clarification，不暗中覆盖；现行Q9固定使用当前有效快照30天全库、PnL>0、胜率>70%、交易次数≥2，无需Q6；与正文或显式参数冲突时澄清，不任意调整阈值。

核心请求Schema示意：

```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["request_id", "session_id", "message"],
  "properties": {
    "request_id": {"type":"string","format":"uuid"},
    "session_id": {"type":"string","format":"uuid"},
    "message": {"type":"string","minLength":1,"maxLength":4000},
    "chain": {"type":"string","enum":["solana"],"default":"solana"},
    "parameters": {"$ref":"#/$defs/Parameters"}
  },
  "$defs": {
    "Parameters": {
      "type":"object","additionalProperties":false,
      "properties": {
        "wallet_address":{"type":"string","pattern":"^[1-9A-HJ-NP-Za-km-z]{32,44}$"},
        "window_days":{"type":"integer","enum":[30,180]},
        "limit":{"type":"integer","minimum":1,"maximum":100},
        "min_pnl":{"type":["string","null"],"pattern":"^-?[0-9]+(?:\\.[0-9]+)?$"},
        "min_win_rate":{"type":["string","null"],"pattern":"^(?:0(?:\\.[0-9]+)?|1(?:\\.0+)?)$"},
        "min_trades":{"type":"integer","minimum":0}
      }
    }
  }
}
```

Schema的format须启用format checker；地址正则后还有字节校验、十进制转换与长度上限、有限数校验；不能仅依赖JSON的字符串类型。

<a id="chat-response"></a>

## 2. 同步结果与统一信封

以下是**无数据示例**，没有虚构钱包或交易：

```json
{
  "request_id": "28ad21a1-4cd0-40ef-96fa-cc4ab6a075c6",
  "session_id": "78c35b51-e6e9-40b7-a8ec-c3b8d2116d40",
  "status": "no_data",
  "code": "NO_DATA",
  "message": "无法确定：当前没有满足条件的钱包数据。",
  "intent": "rank_query",
  "scenario": "top_wallets",
  "data": {"kind": "wallet_rank", "items": []},
  "analysis": null,
  "meta": {
    "chain": "solana", "batch_id": "00000000-0000-0000-0000-000000000001", "as_of": "2026-10-28T00:00:00Z",
    "window_days": 30, "currency": "SOL",
    "roi_basis": "window_gross_buy_capital", "metric_version": "metric-v1",
    "feature_version": "behavior-v1", "trace_id": null, "returned_count": 0,
    "requested_count": 5, "stale": false,
    "parameter_sources": {"window_days":"explicit","limit":"explicit"}
  },
  "error": null,
  "disclaimer": "内容不构成任何投资建议。"
}
```

若完全没有已发布批次，使用DATA_NOT_READY/503而不是上述NO_DATA/200；上例batch为合成示例标识；实际NO_DATA查询必须附已查询批次和as_of。无数据不是模型失败，也不能自动改查别的链。

顶层固定字段：request_id/session_id可在请求解析前失败时为null；status枚举 `ok / partial / no_data / unknown / needs_clarification / error`；intent枚举 `rank_query / similar_wallet / wallet_evaluate / metric_explain / unknown` 或null；scenario为top_wallets、top_win_rate、wallet_period_compare、similar_short、similar_long、similar_steady、similar_rerank、diverse_wallets、performance、wallet_profile、watchlist、diverse_watchlist、metric_definitions等已注册场景或null（Q1/Q2共用top_wallets，以window_days区分；Q3为top_win_rate；Q7为metric_definitions）（纯交易详情导航两者均为null，不新增意图）；data为下列判别联合或null；analysis为下列公开AnalysisSchema或null；error为 `{type:string, retryable:boolean, retry_after_seconds:integer|null}` 或null。message是程序固定说明或已校验摘要，不含未核验算术。返回code不依赖message文字解析。

meta固定字段均必需：chain固定solana；batch_id/as_of/metric_version/feature_version/trace_id可空；window_days=30/180/null；currency=SOL；roi_basis固定字符串；returned_count/requested_count非负整数；stale布尔；parameter_sources仅允许已知参数键，值enum explicit/message/context/default。时间使用RFC3339 UTC。

### 2.1 data 判别联合

各kind对象均只包含kind/items；items为以下严格对象（纯导航的 wallet_links 见2.2），拒绝未声明字段。数值金额/比率均为有限十进制字符串，null表示不可计算，不用0替代；整数不字符串化。指标及聚合记录附evidence_id，由程序生成并可追溯batch及主键；wallet_links 仅作导航，不伪造证据ID或业务快照。

|kind / 对应场景|items每项字段|
|---|---|
|wallet_rank / Q1,Q2,Q3及历史全库watchlist|rank:int，wallet_address:address，explorer_url:string，pnl_sol:decimal，roi:decimal/null，win_rate:decimal/null，win_rate_percent:decimal/null（可选，仅Q3胜率榜填充），trade_count:int，closed_trades:int，token_count:int，data_coverage:ratio，reasons:string[]，risk_codes:string[]，evidence_id:string|
|wallet_period_comparison / 兼容双窗口查询|wallet_address:address，explorer_url:string，window_days:30/180，available:boolean，pnl_sol:decimal/null，roi:decimal/null，win_rate:decimal/null，trade_count:int/null，data_coverage:ratio/null，missing_reasons:string[]，evidence_id:string/null|
|similar_wallets / Q4,Q5|rank:int，wallet_address:address，explorer_url:string，similarity:decimal（-1到1原始余弦），cosine_distance:decimal（0到2），pnl_sol:decimal，roi:decimal/null，win_rate:decimal/null，trade_count:int，evidence_id:string；不再有final_score/common_features|
|similar_wallet_ranking / Q5|rank:int，wallet_address:address，explorer_url:string，similarity:ratio，pnl_sol:decimal，roi:decimal/null，win_rate:decimal/null，trade_count:int，evidence_id:string|
|metric_definitions / Q7|code:enum(pnl,win_rate,roi,trade_count)，name:string，meaning:string；不含钱包地址和市场证据ID|
|wallet_profile / Q8|wallet_address:address，explorer_url:string，pnl_sol:decimal，roi:decimal/null，win_rate:decimal/null，trade_count:int，evidence_id:string；拒绝其他指标字段|
|wallet_watchlist / 现行Q9|与wallet_profile相同的四指标与身份字段，增加rank:int、reasons:string[]、risk_codes:string[]；不包含closed_trades/token_count/data_coverage/features|
|wallet_evaluation / 兼容performance|wallet_address:address，explorer_url:string，pnl_sol:decimal，roi:decimal/null，win_rate:decimal/null，trade_count:int，closed_trades:int，token_count:int，data_coverage:ratio，features:Feature[]，evidence_id:string|

Q1为30D盈亏Top5，Q2为180D盈亏Top5，Q3为30D胜率Top5，Q9为30D最多10个。兼容双窗口查询使用同一批次/钱包，items按30D、180D顺序最多两个槽位；缺窗口的槽位available=false、指标和evidence_id为null并列出原因，不能把0或另一窗口当作事实；仅一窗口可用时200 PARTIAL_DATA/partial，两个都无数据时NO_DATA/no_data。兼容双窗口查询的meta.window_days=null，具体窗口由各item表达；requested_count=2，returned_count按available=true的记录数统计。

Q5使用similar_wallet_ranking，按原窗口PnL重排rank，目标/候选向量按原版本直接计算相似度；不返回也不重算RRF final_score，不运行KNN/BM25；指标和相似度从原批次重读，成员不得超出授权来源的实际候选，不补齐5个、不只保留盈利者。context_summary保留来源引用，服务解析出candidate_set_ref；该引用不可由公开参数绕过会话归属指定。Q5源批次缺失/撤销返回DATA_NOT_READY，源快照过期按DATA_STALE；指代缺失/歧义返回NEEDS_CLARIFICATION。meta.batch_id/window_days沿用源结果。

Feature字段保持name（受控词典）、value（decimal/null）、unit（受控单位）、source（database/user_reported）、evidence_id。Q8的analysis.summary为三个授权summary_points按顺序以中文句号连接的三句话；前端只显示summary一次，strengths/risks/limitations为空。Q8不在data添加交易者类型或身份置信度。移除旧token_trend、group_comparison、token_buyers与买入钱包预览；首版不接受token_address/lookback_days参数。

<a id="wallet-links"></a>

### 2.2 钱包交易详情外链

仍使用 `POST /v1/chat`。明确追问钱包具体交易时，程序先鉴权、检查幂等与会话归属，从显式参数、当前输入或唯一会话指代解析钱包地址，再执行 base58 解码32字节校验。地址缺失/冲突则 needs_clarification，不猜测。纯导航分流在选业务快照和调用模型之前完成，不读交易库、不启动图工具，也不新增业务意图或 HTTP 接口。

固定模板为 `https://explorer.solana.com/address/{wallet_address}`，默认 Solana 主网；由程序使用已校验地址拼接，用户、检索内容和模型不能指定域名、路径或查询参数。普通钱包结果也由程序补上 explorer_url；前端将它渲染为“查看链上交易”，仅用户主动点击时打开，禁止自动抓取、预览或嵌入远程内容。外链目的页由用户自行查看，不作为本次指标或特定买入行为的核验结果。[Solana 官方浏览器使用说明](https://solana.com/docs/payments/interacting-with-solana)。

纯导航响应沿用统一信封：`status=ok`、`code=OK`、`intent=null`、`scenario=null`、`analysis=null`、`error=null`，message 固定说明“可点击链接查看该钱包的链上交易记录”。data 使用新增种类 `{kind: "wallet_links", items: [{wallet_address, explorer_url}]}`；一行只含这两个字段，不包含签名、成交价格、金额或收益。此路径不要求地址已存在于本地指标库，也不保证该地址有交易；它仅生成导航入口。

meta 沿用固定字段：chain=solana、currency=SOL、roi_basis 保持固定值；batch_id/as_of/metric_version/feature_version/window_days 均为null，stale=false、requested_count=returned_count=1，trace_id 按可用观测填写，parameter_sources 记录 wallet_address 来源。链接不入业务表；仅随最终响应保存到对话日志。请求仍满足幂等/会话隔离规则。

新版Q2为180D榜单、Q5为相似候选排序，不查询代币买入或交易签名。用户要求某笔交易的解释时只返回能力说明及钱包入口，不让模型生成虚构的交易复盘。

<a id="interpretation-plan"></a>

## 3. 模型内部解读计划（P0）

解释模型只返回以下InterpretationPlan，不输出对外AnalysisSchema。模型输入为服务端当前SQL事实的符号视图（fact_id、受控含义代码、允许位置），不含原始用户数值、第三方正文或可用于算术的业务操作数；不挂工具。调用方必须先完成请求、SQL模板与事实目录授权。

```json
{
  "type": "object",
  "additionalProperties": false,
  "required": [
    "verdict",
    "summary_fact_ids",
    "strength_fact_ids",
    "risk_fact_ids",
    "profile_points",
    "limitation_fact_ids"
  ],
  "properties": {
    "verdict": {
      "type": "string",
      "enum": [
        "positive_with_risks",
        "mixed",
        "negative",
        "undetermined"
      ]
    },
    "summary_fact_ids": {
      "type": "array",
      "maxItems": 5,
      "uniqueItems": true,
      "items": {
        "type": "string",
        "minLength": 1,
        "maxLength": 64
      },
      "minItems": 1
    },
    "strength_fact_ids": {
      "type": "array",
      "maxItems": 5,
      "uniqueItems": true,
      "items": {
        "type": "string",
        "minLength": 1,
        "maxLength": 64
      }
    },
    "risk_fact_ids": {
      "type": "array",
      "maxItems": 5,
      "uniqueItems": true,
      "items": {
        "type": "string",
        "minLength": 1,
        "maxLength": 64
      }
    },
    "limitation_fact_ids": {
      "type": "array",
      "maxItems": 5,
      "uniqueItems": true,
      "items": {
        "type": "string",
        "minLength": 1,
        "maxLength": 64
      }
    },
    "profile_points": {
      "type": "array",
      "maxItems": 3,
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": [
          "category",
          "fact_id"
        ],
        "properties": {
          "category": {
            "type": "string",
            "enum": [
              "performance",
              "activity",
              "caution"
            ]
          },
          "fact_id": {
            "type": "string",
            "minLength": 1,
            "maxLength": 64
          }
        }
      }
    }
  }
}
```

Q8计划示例（这些ID须已由当前SQL命题授权，不是模型新建的事实）：

```json
{
  "verdict": "positive_with_risks",
  "summary_fact_ids": [
    "F_PNL",
    "F_SAMPLE"
  ],
  "strength_fact_ids": [
    "F_PNL"
  ],
  "risk_fact_ids": [
    "F_SAMPLE"
  ],
  "profile_points": [
    {
      "category": "performance",
      "fact_id": "F_PNL"
    },
    {
      "category": "activity",
      "fact_id": "F_ACTIVITY"
    },
    {
      "category": "caution",
      "fact_id": "F_SAMPLE"
    }
  ],
  "limitation_fact_ids": []
}
```

严格Schema后仍校验每个ID来自当前可信FactCatalog、对应钱包/窗口/批次及允许用途；verdict只可在SQL命题/冻结策略授权的集合内选择。summary_fact_ids至少1项；undetermined必须引用局限事实，positive_with_risks必须引用风险或局限。Q8的profile_points恰好3条，依次为performance/activity/caution；其他场景为空数组。不接受任意text、value、ROI、公式、SQL、URL或未声明字段。允许的事实ID不能由客户端或模型自行创建；输入检测放行不代表工具或计划自动获得授权。

Renderer按计划选择已审核模板，使用SQL生成的value_text/display_text构建data和下列公开analysis，百分转换、四舍五入、差值与排名均不在Python/前端或模型执行。无模板的计算不提供。详细校验核和拒绝分支见[安全参考](security_reference.md#security-detail-4)。对外响应字段不变，不新增HTTP接口。

<a id="analysis-schema"></a>

## 4. 对外AnalysisSchema与路由校验

路由、工具计划和内部解读计划都采用 `extra=forbid` 的Pydantic模型/等价JSON Schema并在本地再次验证；供应商structured output只是一层辅助。推荐实际实现时将这些Schema保存为独立文件并为每种工具提供自己的args Schema。

路由模型必须精确符合：

```json
{"type":"object","additionalProperties":false,"required":["intent"],"properties":{"intent":{"type":"string","enum":["rank_query","similar_wallet","wallet_evaluate","metric_explain","unknown"]}}}
```

对外AnalysisSchema（由服务端Renderer构建，禁止直接采纳模型同形JSON）：

```json
{
  "type": "object",
  "additionalProperties": false,
  "required": [
    "verdict",
    "summary",
    "strengths",
    "risks",
    "summary_points",
    "evidence_ids",
    "limitations"
  ],
  "properties": {
    "verdict": {
      "type": "string",
      "enum": [
        "positive_with_risks",
        "mixed",
        "negative",
        "undetermined"
      ]
    },
    "summary": {
      "type": "string",
      "maxLength": 1000
    },
    "strengths": {
      "type": "array",
      "maxItems": 5,
      "items": {
        "$ref": "#/$defs/Claim"
      }
    },
    "risks": {
      "type": "array",
      "maxItems": 5,
      "items": {
        "$ref": "#/$defs/Claim"
      }
    },
    "summary_points": {
      "type": "array",
      "maxItems": 3,
      "items": {
        "$ref": "#/$defs/ProfilePoint"
      }
    },
    "evidence_ids": {
      "type": "array",
      "uniqueItems": true,
      "items": {
        "type": "string"
      }
    },
    "limitations": {
      "type": "array",
      "maxItems": 8,
      "items": {
        "type": "string",
        "maxLength": 300
      }
    }
  },
  "$defs": {
    "Claim": {
      "type": "object",
      "additionalProperties": false,
      "required": [
        "text",
        "evidence_ids"
      ],
      "properties": {
        "text": {
          "type": "string",
          "maxLength": 300
        },
        "evidence_ids": {
          "type": "array",
          "minItems": 1,
          "uniqueItems": true,
          "items": {
            "type": "string"
          }
        }
      }
    },
    "ProfilePoint": {
      "type": "object",
      "additionalProperties": false,
      "required": [
        "category",
        "text",
        "evidence_ids"
      ],
      "properties": {
        "category": {
          "type": "string",
          "enum": [
            "performance",
            "activity",
            "caution"
          ]
        },
        "text": {
          "type": "string",
          "maxLength": 300
        },
        "evidence_ids": {
          "type": "array",
          "minItems": 1,
          "uniqueItems": true,
          "items": {
            "type": "string"
          }
        }
      }
    }
  }
}
```

公开输出约束：Q8正常解释时summary_points恰好3项，依次为performance、activity、caution，类别不得重复；每点有当前钱包/窗口证据，数据缺失仅按四指标NULL状态说明，不引入其他质量指标或填造数值。无有效钱包事实时走no_data，不硬凑三点。兼容performance及其他解读场景summary_points为空数组；Q7指标释义则analysis=null；Q8取消type_candidates与身份confidence，不推断普通交易者/机器人身份。兼容performance的undetermined须有limitations；Q8的局限写入第三句话，不重复放入limitations。证据ID必须属于当前固定批次，summary不得引入新钱包或数值。label置信度仍是数据库风格过滤属性，与被取消的LLM身份置信度不同。

兼容双窗口查询只解释两个窗口的已有差异，不把180D与30D总PnL直接当作前后期改善；Q5由SQL排序，解释不能改动成员、窗口和次序。rank/tool planner仅允许 `{action:"call",tool_id:受控枚举,args:严格参数}` 或 `{action:"finish"}`，不接受自由thought字段。密钥、数据源和模型配置均不受用户参数控制。

模型内部计划结构/事实授权校验失败后最多2次修复；有原始数据可返回partial，analysis=null且message固定为“模型输出校验失败，以下仅展示已核验的原始数据。”；没有数据只能固定“无法确定”。不能把损坏JSON或未经校验token流直接转发给前端。

<a id="error-codes"></a>

## 5. 错误码与HTTP状态

|HTTP|code|status|对外行为|
|---|---|---|---|
|200|OK|ok|SQL数据与程序渲染解释均有效|
|200|PARTIAL_DATA|partial|兼容双窗口查询仅一窗口有数据，明确缺失项，不跨窗口补造|
|200|NO_DATA|no_data|空items，固定无法确定，不调用生成|
|200|VECTOR_NOT_FOUND|no_data|目标钱包暂无同版本向量，不在线Embedding|
|200|UNKNOWN_INTENT|unknown|固定话术：“你好，我支持查询 Solana 聪明钱收益、找相似钱包、解读交易指标和筛选观察清单，欢迎换个问题试试。”|
|200|NEEDS_CLARIFICATION|needs_clarification|缺地址/歧义/参数冲突；data=null|
|200|LLM_INVALID_JSON / MODEL_TIMEOUT / AGENT_LIMIT|partial|已有原始数据，analysis=null；error记录可重试情况|
|400|INVALID_ARGUMENT|error|字段、地址、金额或会话格式不合法|
|400|UNSUPPORTED_CHAIN|error|仅支持Solana；含0x的40位十六进制地址也按此返回，不转为Solana地址|
|401|UNAUTHORIZED|error|缺失或无效API Key|
|403|FORBIDDEN|error|主体不拥有会话或没有权限|
|409|SESSION_BUSY / IDEMPOTENCY_CONFLICT|error|并发冲突或重复ID内容不一致|
|413|PAYLOAD_TOO_LARGE|error|正文超限|
|429|RATE_LIMITED|error|返回Retry-After与retry_after_seconds|
|502|ROUTE_FAILED / LLM_INVALID_JSON|error|无法路由或无原始数据可降级|
|503|DB_UNAVAILABLE|error|不暴露堆栈，不走外部数据补救|
|503|DATA_NOT_READY / DATA_STALE|error|无发布批次或数据过期；无法确定|
|504|MODEL_TIMEOUT / REQUEST_TIMEOUT|error|无原始证据或全局deadline耗尽|
|500|INTERNAL_ERROR|error|安全固定说明+request_id，详细原因仅内部日志|

统一捕获框架默认422验证错误改为400信封；网关401/413/429也使用相同错误模板和免责声明。JSON retry/LLM timeout在有可验证数据时200 partial，没有则对应502/504；错误分类优先保留根因，不统一伪装NO_DATA。

<a id="readiness"></a>

## 6. 内部就绪探测

`GET /health/ready` 仅由内部部署探针调用，限制网段并使用内部服务凭据，不接入 FastGPT 对话工作流。

检查本地事实只读连接、会话日志存储、已发布快照及新鲜度、模型配置是否完整；全部可用返回 HTTP 200，否则 503。不在每次探测中调用模型、Dune 或 Langfuse；外部依赖的活性由后台探针与熔断状态维护。

响应为 `{status: "ok"|"error", code: "READY"|"NOT_READY", checks: {database: "ok"|"error", session_store: "ok"|"error", snapshot: "ok"|"error", configuration: "ok"|"error"}, disclaimer: "内容不构成任何投资建议。"}`，不暴露连接信息、密钥或内部错误。

进程存活由部署平台的进程/端口检查判断，ETL 运行状态由调度与监控管理。

P0错误映射：输入/工具越权为403 FORBIDDEN，非法参数/额外交易字段为400 INVALID_ARGUMENT；无效解读计划沿用LLM_INVALID_JSON及partial/502降级规则。内部记录rule_ids、策略/SQL版本及计划拒绝原因，不将攻击全文、密钥或原始模型文字下发给用户。


### Q4～Q6基线RAG契约补充（2026-11-13）

- 请求结构不变，最新问句见设计文档第2章。Q5写明Q4/短线时，只选同会话最近五轮内的similar_short来源，不能替换为Q6；无来源请求澄清。
- Meta增加 `rag_mode: "baseline" | null`、`source_request_id: string | null`；只有Q5返回来源请求ID，Q4/Q6为空。非RAG场景rag_mode为空。
- 当前Q4/Q5已移除final_score和common_features，只返回四指标原始余弦相似度和余弦距离；本小节其余Q5/Q6编号属于历史兼容定义。
- 三者成功时analysis.summary为一句话，evidence_ids为实际候选的认证引用；组内共同总结覆盖全部返回候选，Q5点评只引用第一名。
- 内部新增独立RagSummary：`{"summary":"授权短句连接的一句话。","claim_ids":["本请求ID"]}`，最多两条且不得重复；逐字校验短句连接，不能增加自由推断或数值。Q8及兼容performance的InterpretationPlan不变；Q7使用独立指标词典。
- 生成失败时HTTP200/partial，保留已核验data，analysis=null；来源/快照/数据库失败不由模型补造。

细节和两阶段评测见[基线说明](rag_baseline.md)。


### RAG优化开关与诊断补充

后端 `AGENT_RAG_OPTIMIZATION_ENABLED=false|true` 决定baseline/optimized，显式布尔值优先于兼容RAG_MODE；需要重启。公开ChatRequest/Parameters未增加配置字段，客户端不能按请求切换。
meta.rag_mode扩展为baseline/optimized/null；meta.rag_diagnostics为可空对象，字段为：

```json
{
  "policy_version": "metrics4-filter-v1",
  "candidate_budget": 20,
  "query_count": 2,
  "vector_candidates": 0,
  "keyword_candidates": 0,
  "fused_candidates": 0,
  "filtered_candidates": 0,
  "returned_count": 0
}
```

以上是字段结构示意，实际值由SQL生成，仅优化检索有结果时返回；关键词数量为两路去重后的地址数。基线和Q5诊断为空，空检索也不伪造计数。
当前similarity=1-distance，取消综合分和风格分；两模式最终均按余弦距离排序。兼容similar_rerank仅在授权来源集合中按PnL排序。
Q5非空来源的rag_mode必须与当前服务一致；切换后未重查Q4返回NEEDS_CLARIFICATION；无候选来源仍为NO_DATA。
优化Q5额外提供WINNER_WIN_RATE认证命题，不改变公开analysis结构或证据守卫。
运行与方法表见[RAG双模式说明](rag_baseline.md)。


## 第二阶段v3增量契约（2026-11-15）

本节覆盖上文旧Q5/Q6编号。Q4=similar_short，Q5=similar_long（不限定steady），Q6=diverse_wallets；均归属similar_wallet intent，复用POST /v1/chat。parameters.limit在Q6为代表数量1～3，Top20是固定候选池，不能传limit=20；Q6固定30天、不接受目标钱包及额外筛选条件。

Q4/Q5的data.kind=similar_wallets，data.items为候选，新增data.target为目标Metrics或NULL，包含地址、explorer_url、pnl_sol、roi、win_rate、trade_count、evidence_id。meta.returned_count仍只计items；目标对照另行渲染。共同总结的引用可以覆盖目标和全部候选，最多6个钱包，不仅限items。

Q6新增data.kind=diverse_wallets；items每条含Metrics及rank、pnl_rank（原Top20名次）、selection_score、style_description（兼容字段名，现为四指标表现说明）和features（PnL、ROI、胜率、交易次数四条证据）。data.target为NULL。meta.diversity_diagnostics返回policy_version、pool_count、available_count、returned_count、lambda、min_distance、style_axes、mean_pair_distance；无结果时为空。data/analysis仍由Strict模型校验，生成失败partial保留列表。

Q6差异是事实描述，不代表聚类得到三种策略或投资风险分类。旧similar_rerank和similar_steady仅保留兼容语义。新版策略与测试见[设计第8章](design.md#section-8)。


## Q9来源绑定增量契约（现行）

Q9新场景为rank_query / diverse_watchlist。客户端仍仅发送message、session_id、request_id及现有parameters；不新增可由客户端指定的候选数组、来源请求ID或batch_id。示例：

```text
在上面Q6得到的这20个钱包范围内，筛选最近30天已实现盈亏大于0、胜率高于70%、交易次数不少于2次的钱包，按盈亏降序给我最多10个观察清单。
```

Q6在会话context_summary中保存完整原池pool_wallets（最多20个）、pool_policy=profit-top20-30d-v1；这与data.items的最多3个代表分开。Q6/Q9的meta新增candidate_pool_count（0～20）；Q9的meta.source_request_id引用来源Q6，batch_id/as_of/window_days沿用原批次，data.kind=wallet_watchlist，analysis=null，rag_mode=null。无需前端重新提交或重建Top20。

Q9不查wallet_vectors，不需要RAG优化；原池中没有向量的钱包也可凭财务指标入选。Q6生成失败但保留列表或没有代表、仍存在原财务池时，可继续Q9。旧Q6记录没有完整池策略时要求重做Q6，不能悄悄恢复为全库查询。

固定阈值为PnL>0、win_rate>0.70、trade_count>=2；最多10个，数量参数不能误用源池20。按原PnL降序、地址升序打破并列；reason codes为SOURCE_Q6_TOP20、PNL_POSITIVE、WIN_RATE_GT_70_PERCENT、TRADE_COUNT_GTE_2。无来源NEEDS_CLARIFICATION，空池或无匹配NO_DATA，跨用户/会话或来源校验失败FORBIDDEN，原批次过期/撤销沿用DATA_STALE/DATA_NOT_READY，不切latest。

旧watchlist的全库60%/30次逻辑仅保留历史兼容，不是新Q9。策略、链路及测试见[设计8.6](design.md#section-8-6)。


## Q1/Q2榜单展示约定

Chatbot所有结果中的钱包地址统一显示为完整纯文字，不显示可点击链接或跳转图标；榜单、胜率榜及普通钱包卡片均适用。接口explorer_url字段继续保留并校验，前端不将其渲染为链接。

支持“最近30天Solana已实现盈亏TOP5钱包地址？”及180天版本。scenario=top_wallets、data.kind=wallet_rank；前端只显示item.rank、item.wallet_address、item.pnl_sol三列。另有独立的top_win_rate胜率榜，见下文；现行Q9的diverse_watchlist使用独立wallet_watchlist，展示排名/地址/四指标，不套用Q1/Q2三列榜单。

接口继续保留完整RankItem供核验和兼容，不删除字段或修改数值。正常页面隐藏逐钱包原因/风险代码及额外分析，只保留简短窗口标题、表格与免责声明；异常和partial仍显示明确状态/原因。金额仅字符串去尾零，不转换JS Number。完整规则及测试见[设计14.5](design.md#section-14-5)。

## Q3历史胜率榜展示约定

“最近30天Solana胜率TOP5的钱包地址？”对应intent=rank_query、scenario=top_win_rate、data.kind=wallet_rank。按有效快照中的win_rate降序、closed_trades降序、钱包地址升序，返回最多5个；也支持180天及明确TOP数量。胜率NULL排除，0%保留，不默认过滤亏损或小样本钱包。普通API及读库权限、批次新鲜度、幂等与持久化逻辑不变，不依赖RAG。

此问现为标准Q3，替换原“指定钱包30天交易数据”需求及旧测试中的双窗口比较Q3。旧`wallet_period_compare`接口仍兼容，但不再占用Q3编号。HTTP Mock的Q3录制也为胜率榜，旧比较录制使用LEGACY_COMPARE。

此场景RankItem增加可选`win_rate_percent: string|null`，其值来自SQL视图的两位小数百分比，如`"66.67"`表示66.67%；原`win_rate`仍为0到1的原精度比例字符串。小样本按AGENT_MINIMUM_CLOSES阈值在risk_codes附加SMALL_SAMPLE（仅提示，不用于过滤），仍保留closed_trades、pnl_sol等核验字段。

前端只显示排名、钱包地址、胜率三列，百分比字段只做字符串去尾零并加%，不由JavaScript或模型重算；SMALL_SAMPLE显示“样本较少”。保留统计口径与历史不代表未来的提示。空结果/partial/error不伪装为成功榜单。完整实现、测试与重启方式见[设计14.6](design.md#section-14-6)。


## 2026-11-17相似查询接口变更

Q4/Q5及兼容相似查询统一为四指标表现检索，顺序PnL、ROI、胜率、交易次数；标准化规则见设计第8章。SimilarItem仅保留排名、地址、原指标、similarity、cosine_distance、证据，不再接受或返回final_score/common_features。前端不显示综合得分或行为特征，仅保留原业务指标及两个相似性字段。

similarity为原始余弦[-1,1]，等于1-cosine_distance；不再使用1-D/2。meta增加similarity_basis=pnl_roi_win_rate_trade_count与similarity_version=performance4-log-z-cosine-v1。优化诊断policy_version=metrics4-filter-v1，fused_candidates只是去重候选计数。旧QUERY_VERSION_CHANGED为HTTP409，retryable=false，须新请求ID重查；旧相似来源用于兼容重排时NEEDS_CLARIFICATION。

这是相似查询的有意契约变更，客户端不能继续假设similarity非负或读取已删除字段。其他场景（尤其Q6独立差异化选择）的业务数据契约不随之改成四维。无需数据库迁移或重新导入钱包数据。


## Q6先结论后指标（2026-11-17）

Q6问法为“查询最近30天Solana已实现盈亏前20钱包，从中选出3个交易表现差异化的钱包，请用两句话概括它们的差异，然后展示各自的指标”。原Top20及代表选择不变。

analysis.summary恰好两句话：第一句先胜率、后PnL的最高/并列/缺失结论，第二句补充ROI和交易次数。赢家由SQL按原精度比较；编号与items.rank一致，每条结论证据覆盖全部所选代表。严格按SQL认证文本拼接，不由模型重算或编造。数据、胜率、PnL均相同时如实说明，负PnL最高仍需说明亏损。

data.items新增roi_percent:string|null、win_rate_percent:string|null，SQL round(ratio*100,2)生成，不含百分号；前端仅去尾零后加%。原roi/win_rate比例和四条features证据保持。style_description保留兼容，逐钱包数字展示使用data.items，不从摘要反解析。

meta.diversity_diagnostics.explanation_policy改为win-pnl-first-two-sentences-v1；原选择policy_version仍为diversity-mmr-v1。旧Q6摘要缓存回放409 QUERY_VERSION_CHANGED，新请求可查询，Q9来源范围不变。

前端仅Q6先显示summary，再显示“编号、地址、胜率、PnL、ROI、交易次数”表格；地址仍纯文字。partial无有效摘要时只提示降级并展示指标，error/no_data不编造结论。完整规范见[设计8.8](design.md#section-8-8)。

## Q7：交易指标释义（metric_definitions）

请求message示例：`请解释 PnL、胜率、ROI、交易次数这四个交易指标分别是什么意思？`；除常规request_id/session_id外，不需要钱包、窗口或其他parameters；非空市场参数需要澄清。live模式仍经Jev分类，服务端词典生成释义，不调用GLM/工具/市场快照。项目公式与测试见[设计14.7](design.md#section-14-7)。

成功返回`status=ok, code=OK, intent=metric_explain, scenario=metric_definitions`，`data.kind=metric_definitions`，items严格为`{code,name,meaning}`。支持单项及多项，按首次提及顺序去重。序列化的data.target=null，analysis=null；meta.batch_id/as_of/window_days/rag_mode=null，requested_count/returned_count为实际释义数，data_source=project_metric_glossary_v1、is_mock=false。仍执行认证、会话归属、幂等和最终响应持久化。前端按名称/含义两列表格展示，不套用钱包卡片；不要把meta默认currency/roi_basis当成某个钱包的市场快照。

旧performance钱包评价保留，既有客户端仍可查询；独立mock_api的Q7已改为词典，旧录制用LEGACY_PERFORMANCE指定。未支持的问题继续UNKNOWN_INTENT，释义不绕过InputGuard。

## Q8/Q9四指标回答契约（2026-11-17）

现行Q8使用data.kind=wallet_profile，现行Q9使用wallet_watchlist，取代其旧wallet_evaluation/wallet_rank形状。items字段见2.1，四指标之外只保留身份、排名及证据/筛选原因元数据。前端按scenario强制四指标白名单，新旧kind均不能回退到完整卡片；仅显示新版kind且answer_policy正确的Q8概括，旧版解读隐藏并提示重新查询。旧performance和历史全库watchlist的API形状保持兼容，历史watchlist的页面也简化为四指标。

Q8标准180天查询仍通过Jev分类及GLM事实ID计划，最终summary严格三句话（PnL/ROI→胜率/次数→缺失或历史局限）。模型未接收16项特征，输出不能引入币种数、平仓数、覆盖率。ROI/胜率为null时明确无法判断，不冒充0；无记录NO_DATA，模型失败保留partial和仅四指标原始数据。

兼容diverse_watchlist仍绑定Q6原Top20与原30天批次；现行filtered_watchlist改为当前快照30天全库，PnL>0、win_rate>0.70、trade_count>=2，按PnL降序最多10条；ROI只展示。不查询pgvector、不运行LLM解释；analysis=null。meta.answer_policy为profile-four-metrics-three-sentences-v1或watchlist-four-metrics-v1，旧缓存版本不符409 QUERY_VERSION_CHANGED。meta.feature_version若存在只用于快照溯源，不表示本题使用行为特征。

详细实现、前端及测试命令见[设计14.8](design.md#section-14-8)。

2026-11-18页面兼容修复：Q8的四指标原始卡片不显示reasons/risk_codes/missing_reasons列表；Q9只显示排名、地址及四指标，忽略旧analysis与旧展示message。错误/无数据提示继续保留。时间、窗口与免责声明不是额外交易指标。本次API查询与筛选条件无变更，部署时需要刷新或发布新的前端构建。

## UNKNOWN_INTENT友好提示（2026-11-18）

未知问题统一返回HTTP200、status=unknown、code=UNKNOWN_INTENT、intent=unknown，message精确为：

> 你好，我支持查询 Solana 聪明钱收益、找相似钱包、解读交易指标和筛选观察清单，欢迎换个问题试试。

data、analysis、meta.batch_id为null。正式服务与Mock接口共用routing.UNKNOWN；前端直接展示message。仅适用于已识别的未知意图，NEEDS_CLARIFICATION、FORBIDDEN、模型/数据库错误不改写成此提示。默认启用未知问题兜底，安全演示明确关闭时仍遵循原开关配置。旧请求重试保留原有幂等响应，新话术请用新请求验证。详见[设计14.9](design.md#section-14-9)。

## 现行Q9：filtered_watchlist（2026-11-18）

标准问题为“筛选最近30天已实现盈亏大于0、胜率高于70%、交易次数不少于2次的钱包，按盈亏从高到低，给我最多10个的观察清单。”。不依赖Q6，不继承180天上下文，查询当前有效快照中全部eligible且非blocked的Solana钱包。

固定PnL>0、win_rate>0.70、trade_count>=2，按PnL降序/地址升序，默认最多10个。允许请求更少；超过10、180天、阈值/比较符冲突或指定单钱包时需要澄清。按原精度筛选，不先四舍五入；ROI为NULL只显示缺失，不额外排除。无匹配为NO_DATA，不引导先查询Q6。

intent=rank_query、scenario=filtered_watchlist、data.kind=wallet_watchlist，items沿用严格四指标加身份/排名/溯源结构；analysis=null。meta.answer_policy=filtered-watchlist-four-metrics-v1，source_request_id/candidate_pool_count/rag_mode均为null，不返回虚假Q6来源。Jev仍进行route/plan，不调用GLM解读或pgvector。

显式要求“Q6/这20个钱包”的请求保留diverse_watchlist来源绑定；旧60%/30次watchlist为兼容能力，不能替代新Q9。前端filtered_watchlist加入四指标白名单，显示排名/地址/四指标六列。详见[设计14.10](design.md#section-14-10)。
