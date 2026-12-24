# FastGPT 联调用 Mock HTTP 接口

这是一个独立的、无数据库依赖的固定示例服务，供前端与 FastGPT 验证 HTTP 请求、表格展示和异常分支。它不调用 SQL、大模型、Dune 或正式业务服务；不需要初始化数据库或运行 ETL。

## 启动

从仓库根目录执行，使用已安装项目依赖的 Python 环境：

```bash
.venv/bin/python -m smart_money_agent.mock_api --host 0.0.0.0 --port 8001
```

首次安装环境可按根目录说明安装依赖和在线包；启动这个 mock 模块不需要配置 `AGENT_READER_DSN`、`AGENT_SESSION_DSN` 或任何外部服务密钥。

- 本机接口：`POST http://127.0.0.1:8001/v1/chat`
- Swagger 调试页：`http://127.0.0.1:8001/docs`
- 监听参数 `0.0.0.0` 表示接受其他网卡连接；客户端不能把它作为目标地址。

## 最小请求

```bash
curl -s http://127.0.0.1:8001/v1/chat \
  -H 'Content-Type: application/json' \
  -d '{"message":"最近30天，Solana上收益最好的5个交易高手是谁？"}'
```

只有 `message` 必填。服务为省略的请求/会话 ID 自动生成 UUID。

需要固定展示某一场景时，用 `mock_case`，不依赖自然语言识别：

```json
{
  "message": "展示钱包三点画像",
  "request_id": "e7ab54e3-ea22-4aa4-b84b-62ea71d39823",
  "session_id": "94a993d6-0292-4ab7-ad48-1c7eefcaa7a8",
  "chain": "solana",
  "parameters": {
    "wallet_address": "4vJ9JU1bJJE96FWSJKvHsmmFADCg4gpZQff4P3bkLKi",
    "window_days": 30,
    "limit": 5
  },
  "mock_case": "Q8",
  "mock_status": "ok"
}
```

上面的钱包地址是固定示例标识。`parameters` 会做格式校验，但此接口返回预先准备的示例，不能据此验证任意钱包查询、真实筛选或数值计算。

|字段|是否必填|说明|
|---|---|---|
|`message`|是|非空用户问题，最多4000字符|
|`request_id`、`session_id`|否|UUID；省略自动生成，传入则回显，不提供持久会话或幂等保证|
|`chain`|否|默认且仅支持 `solana`|
|`parameters`|否|沿正式接口参数结构，见下表；不执行真实业务查询|
|`mock_case`|否|`Q1`—`Q9`及兼容`LEGACY_COMPARE`、`LEGACY_PERFORMANCE`；明确指定时优先于问题自动识别|
|`mock_status`|否|默认 `ok`；可选 `no_data`、`timeout`、`server_error`|

|`parameters` 字段|格式|
|---|---|
|`wallet_address`|有效 Solana base58 地址；不接受 `0x...` 地址|
|`window_days`|整数 `30` 或 `180`|
|`limit`|1—100的整数|
|`min_pnl`|十进制字符串，例如 `"0"`|
|`min_win_rate`|0—1之间的十进制字符串，例如 `"0.60"`|
|`min_trades`|非负整数，例如 `30`|

## 九种固定场景

|`mock_case`|展示内容|返回 `data.kind`|
|---|---|---|
|`Q1`|30D 收益 Top5|`wallet_rank`|
|`Q2`|180D 收益 Top5|`wallet_rank`|
|`Q3`|最近30天历史胜率Top5（排名、地址、胜率）|`wallet_rank`|
|`Q4`|30D 短线相似钱包|`similar_wallets`|
|`Q5`|固定相似候选的盈利排序|`similar_wallet_ranking`|
|`Q6`|180D 稳健相似钱包|`similar_wallets`|
|`Q7`|PnL、胜率、ROI、交易次数四项指标名称及含义|`metric_definitions`|
|`Q8`|仅四指标、180天三句话概括|`wallet_profile`|
|`Q9`|独立filtered_watchlist：30天>0、>70%、≥2次四指标清单固定示例|`wallet_watchlist`|

不传 `mock_case` 时，服务按问题选择可识别的示例；未知问题返回 `UNKNOWN_INTENT` 和“你好，我支持查询 Solana 聪明钱收益、找相似钱包、解读交易指标和筛选观察清单，欢迎换个问题试试。”。Q5 可以通过 `mock_case="Q5"` 单独调试，不必先发送Q4/Q6；这只用于前端展示，不模拟正式服务的候选归属或多轮恢复规则。

Q7不传mock_case时按提及指标返回子集；显式mock_case="Q7"固定返回完整四项。旧钱包表现评价通过LEGACY_PERFORMANCE或对应表现问题选择。该独立接口仍不调用Jev或会话数据库，不能代替正常8000服务的路由与幂等验证。

## FastGPT 配置

HTTP 节点设置 `POST`、`Content-Type: application/json`，请求正文传入用户问题：

```json
{"message":"{{用户问题}}"}
```

将 `{{用户问题}}` 替换或绑定为工作流实际输入变量。为稳定调试某个 UI，可额外固定 `mock_case`。

按 FastGPT 所在位置选择服务地址：

|FastGPT 运行位置|请求地址|
|---|---|
|与 mock 服务同一台主机、非容器|`http://127.0.0.1:8001/v1/chat`|
|Docker Desktop 容器内，mock 在宿主机|`http://host.docker.internal:8001/v1/chat`|
|同一局域网其他主机|`http://<mock主机的局域网IP>:8001/v1/chat`|
|云端 FastGPT|部署到云端可访问的位置，或使用已配置的可达代理地址；本机 `127.0.0.1` 无法直接访问|

Linux Docker 若未解析 `host.docker.internal`，需在容器配置添加宿主机网关映射，例如 `host.docker.internal:host-gateway`。局域网访问需要主机防火墙允许对应端口。这里没有自动生成公网地址。

返回保持正式接口 JSON envelope，**没有额外的 `answer` 字段**。建议回复节点展示 `message`，指标表读取 `data.items`，解读读取 `analysis.summary` / `analysis.summary_points`；同时保留 `meta.is_mock` 和 `disclaimer`。这些示例结果不用于投资判断。

## 可选鉴权

默认无需 API key。需要鉴权时，在启动前配置：

```bash
export MOCK_API_KEY='replace-with-your-local-mock-key'
.venv/bin/python -m smart_money_agent.mock_api --host 0.0.0.0 --port 8001
```

随后在 FastGPT HTTP 节点增加 Header `X-API-Key: replace-with-your-local-mock-key`。该密钥只属于此独立 mock 服务，与正式服务 `AGENT_API_KEYS` 配置无关。

## 异常分支调试

```bash
curl -i http://127.0.0.1:8001/v1/chat \
  -H 'Content-Type: application/json' \
  -d '{"message":"测试空结果","mock_case":"Q1","mock_status":"no_data"}'
```

替换 `mock_status` 即可验证各分支：

|值|HTTP|模拟行为|
|---|---|---|
|`ok`|200|返回对应固定成功示例|
|`no_data`|200|业务状态 `no_data`，空 `data.items`，`analysis=null`|
|`timeout`|504|立即返回超时 JSON，用于测试客户端错误处理；不会真的等待45秒|
|`server_error`|500|返回固定服务错误 JSON，用于测试5xx分支|

FastGPT 应同时判断 HTTP 状态和响应 `status` / `code`；HTTP 200 的空结果或未知意图不应渲染为正常榜单。所有返回均应保留 mock 标记，避免与[正式在线接口](api_contract.md)混用。

Q3已改为“最近30天Solana胜率TOP5的钱包地址？”，其录制由隔离数据库的正式API/SQL查询产生；自然语言输入和mock_case=Q3均返回top_win_rate。旧双窗口比较录制保留为LEGACY_COMPARE。其余固定样例仍含历史编号，仅供HTTP界面联调，不替代当前业务或真实模型验收。

Q8/Q9固定录制只返回四项指标，Q8正文是三句话，Q9示例不再包含平仓数/币种数/覆盖率。此mock仍不执行真实Q6来源授权或SQL过滤，不能据此验收原Top20绑定；正式服务及测试见设计14.8。

现行Q9示例scenario=filtered_watchlist，meta.answer_policy=filtered-watchlist-four-metrics-v1，来源/候选池计数为空；Mock不需要先执行Q6。显式mock_case仍为固定示例，不能用它替代正式服务的全库SQL正确性验证。
