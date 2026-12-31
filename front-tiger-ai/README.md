# FinTiger AI — Frontend

React 18 + Vite 移动端对话页面，按 backend-tiger-ai `docs/design.md` 第 14 章及
`docs/api_contract.md` 接入同步 JSON 接口 `POST /v1/chat`。

## 启动

需要 Node.js 22+。先启动 backend-tiger-ai 后端（默认 `http://127.0.0.1:8000`），再运行：

```bash
npm install
cp .env.example .env.local
# 编辑 .env.local，填写后端地址和 API Key
npm run dev
```

已有 `.env.local` 时直接编辑，不要覆盖。开发地址为 `http://localhost:5173`，
开发服务器允许同一 Wi-Fi 下手机通过 Network 地址访问。

```dotenv
CHAT_BACKEND_URL=http://127.0.0.1:8000
CHAT_API_KEY=填入后端已配置的密钥
```

`CHAT_BACKEND_URL` 是后端根地址，转发层固定调用其 `/v1/chat`。
`CHAT_API_KEY` 对应后端 `AGENT_API_KEYS` JSON 对象中的某一个 **key**，
不是其 principal 值，也不是模型供应商的 Key。后端本地配置通常位于
`../backend-tiger-ai/smart_money_agent/.env`，加载逻辑见后端 `settings.py`。
修改配置后重启 front-tiger-ai 服务。

密钥只由服务端读取，不使用 `VITE_` 前缀、不写入浏览器请求或产物。
旧 `VITE_CHAT_API` 和前端内置模拟回复已移除。配置不完整时页面会显示明确错误。

## 页面语言

首页 Q1–Q3、输入提示、按钮和交易表格默认使用英文。可在 `../backend-tiger-ai/smart_money_agent/.env` 中设置 `AGENT_QUESTION_LOCALE=zh` 切换中文，或在前端 `.env.local` 单独指定 `en` 或 `zh`。优先使用进程环境变量，其次是前端配置、后端配置。只有语言代码进入客户端。

修改后重启 `npm run dev`。静态部署需要重新执行 `npm run build` 并发布新的 `dist`。首页快捷问题按所选语言显示。为兼容当前仅支持中文的本地模拟路由，点击快捷问题仍发送对应的中文标准问法。手动输入和重试保留原请求内容。后端返回的分析和指标释义保持原文。

## 请求链路与行为

```text
浏览器 POST /v1/chat（同源，无 API Key）
  → front-tiger-ai 转发层（附加 X-API-Key）
  → backend-tiger-ai POST /v1/chat
```

- 每次新问题生成 UUID `request_id`；同一段对话复用 UUID `session_id`。
  补充信息继续当前会话；“新对话”或刷新页面开始新会话，历史仅保存在内存中。
- 请求体为 `{request_id, session_id, message}`，问题最多 4000 字符，
  可选业务参数由后端从自然语言中解析。前端不传模型、SQL、批次或权限。
- 等待完整 JSON，不使用流式输出。后端默认预算 45 秒，转发层超时 60 秒，
  浏览器超时 65 秒。
- 按 `status/code` 区分正常、部分结果、无数据、未知问题、待补充和失败。
  展示钱包数据、解读、数据时间、模拟数据标记和免责声明。
  数值字符串原样展示，null 显示 `—`，不在前端重算比率、盈亏或排序。
- 模型降级时保留有效数据，`analysis=null` 时不拼凑解释。
  钱包外链只允许后端契约规定的 Solana Explorer 地址。
- 不自动重试。网络失败或后端 `error.retryable=true` 时提供手动重试；
  遵守 `retry_after_seconds` / `Retry-After`，保留原请求 ID 和完整内容。
  参数、认证、权限和幂等冲突错误不提供重试。只允许重试最近失败的请求。
- 不调用或实现 `/health/ready`。

## 构建与部署

```bash
npm test
npm run build
npm start
```

`npm start` 用 Node 服务同时提供 `dist/` 静态资源与 `/v1/chat` 转发，
默认监听 `127.0.0.1:5173`，可通过 `HOST`、`PORT` 调整。
按优先级读取进程环境变量、`.env.production.local`、`.env.production`、
`.env.local`、`.env`。静态资源不需要密钥即可构建；运行服务时必须配置密钥。
`npm run preview` 也提供相同的 API 转发功能。

生产部署需同时部署 `server/`、`dist/` 与 `package.json`，不能只部署静态 `dist/`。
Node 生产入口仅使用内置模块。对公网开放时，应放在具备 HTTPS、用户认证和
限流的网关之后；当前转发层使用一个配置的 API 主体，未提供用户账户系统。

## 主要文件

| 文件 | 职责 |
| --- | --- |
| `src/api/chat.js` | 请求 ID、契约、超时和错误解析 |
| `src/hooks/useChat.js` | 会话、消息、并发保护、手动重试 |
| `src/components/ChatResult.jsx` | 钱包指标、解释、业务状态及数据时间 |
| `server/chat-proxy.js` | 固定路径转发、服务端鉴权头及错误透传 |
| `server/index.js` | 生产静态服务与转发入口 |
| `vite.config.js` | 开发/预览转发配置 |
| `tests/` | 客户端契约、转发集成及结果展示测试 |
