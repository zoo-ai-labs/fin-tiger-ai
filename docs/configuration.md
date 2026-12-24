# Configuration

| Purpose | Local file | Runtime working directory |
| --- | --- | --- |
| API, SQL, LLM, RAG, snapshot policy | `backend-tiger-ai/smart_money_agent/.env` | `backend-tiger-ai/` |
| ETL | `backend-tiger-ai/data_etl/.env` | `backend-tiger-ai/data_etl/` |
| Frontend forwarding | `front-tiger-ai/.env.local` | `front-tiger-ai/` |

The launcher sets each working directory explicitly. API startup resolves its package's configuration file; evaluation uses the existing relative `smart_money_agent/.env` from the backend directory. ETL reads its own working-directory configuration. Inherited process environment variables take precedence over files. Root startup does not load or merge all application .env files.

Important backend variables:

```dotenv
AGENT_SNAPSHOT_FRESHNESS_CHECK_ENABLED=false
AGENT_RAG_OPTIMIZATION_ENABLED=false
```

Snapshot expiry checking defaults to true; false allows historical snapshots without changing timestamps, publication/revocation checks or freeze state. The key must include `AGENT_`. Use the same policy for both comparison modes. Model mode `live` uses configured providers; it does not change synthetic fixture data into live chain data.

Frontend variables are `CHAT_BACKEND_URL` and `CHAT_API_KEY`; these are server-only values, not VITE-prefixed browser variables. Each developer maintains private values locally. Templates can be committed after review; real configuration, logs and private experiment settings are excluded from Git.

Restart the affected service after editing configuration. Do not overwrite existing private configuration with a template.
