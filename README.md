# FinTiger AI

FinTiger AI is a read-only Solana wallet analytics chatbot. It combines structured SQL queries, RAG-based wallet comparison and model-assisted explanations, with optional Langfuse observability and repeatable evaluations.

This monorepo contains two independently runnable applications:

| Directory | Application | Stack |
| --- | --- | --- |
| `backend-tiger-ai/` | API, Agent, ETL, database scripts and evaluation | Python 3.12, FastAPI, LangChain Core, PostgreSQL/pgvector |
| `front-tiger-ai/` | Chat UI and authenticated API forwarding | React, Vite and Node.js 22+ |

The Python packages remain `smart_money_agent` and `data_etl`. Database names, schemas and existing dataset versions retain their original identities. The current local ETL uses synthetic wallet fixtures; model mode and data source are separate settings. Synthetic data does not establish current on-chain wallet performance.

## Local setup

Requirements: Python 3.12, Node.js 22+, npm, and PostgreSQL with pgvector. `make` is optional: every target is also available through `python3 scripts/dev.py COMMAND`.

```bash
cd /path/to/fin-tiger-ai
make install-backend
make install-frontend
```

For a new clone, copy the application configuration examples and fill in local values. Existing private configuration must be preserved; the install commands never create or overwrite it.

```bash
cp -n backend-tiger-ai/smart_money_agent/.env.example backend-tiger-ai/smart_money_agent/.env
cp -n backend-tiger-ai/data_etl/.env.example backend-tiger-ai/data_etl/.env
cp -n front-tiger-ai/.env.example front-tiger-ai/.env.local
```

The frontend's `CHAT_BACKEND_URL` is normally `http://127.0.0.1:8000`. Its `CHAT_API_KEY` must match a backend application key, not a model-provider key. The key stays in the Node forwarding service, not in browser assets. See the [configuration guide](docs/configuration.md).

Database provisioning and data publication remain explicit operations: [backend setup](backend-tiger-ai/README.md), [local setup guide](backend-tiger-ai/docs/Web3聪明钱本地开发环境搭建指南.md). Starting the UI or API does not create tables, run ETL or contact Dune.

## Run

Use two terminals:

```bash
make backend
```

```bash
make frontend
```

Or run `make dev` to manage both processes. Backend: http://127.0.0.1:8000. Frontend: http://127.0.0.1:5173. Stop the old applications first if those ports are occupied. The launcher reports conflicts rather than stopping unrelated processes. Ctrl+C stops only the processes it started.

`make check` verifies local dependencies and configuration-file presence without contacting databases or models. If the frontend has not yet been contributed, `make backend` works independently and `make dev` explains what is missing.

For fixed historical data tests, use the existing backend setting `AGENT_SNAPSHOT_FRESHNESS_CHECK_ENABLED=false`. The default is true. Missing, unpublished, revoked and future-dated snapshots remain invalid. Changing this flag requires restarting the API and does not update the data. `AGENT_RAG_OPTIMIZATION_ENABLED=false/true` selects baseline/optimized retrieval. Keep all other comparison settings and the data batch identical.

```bash
AGENT_SNAPSHOT_FRESHNESS_CHECK_ENABLED=false AGENT_RAG_OPTIMIZATION_ENABLED=false make backend
```

## Tests and evaluation

```bash
make test
make build-frontend
```

`make test` runs launcher tests, backend tests excluding opt-in real-model tests, then the frontend build and tests. `make test-frontend` builds the frontend before its integration tests. Database integration tests require the explicitly configured `SM_TEST_ADMIN_DSN` and create a temporary database; without it, they are reported as skipped. Test output must not be described as complete database or live-model validation when those tests were not run.

Existing evaluation commands run from the backend directory, using the same configuration and dataset interfaces:

```bash
make eval ARGS="--dataset-version YOUR_DATASET_VERSION --mode baseline --questions Q6"
make eval ARGS="--dataset-version YOUR_DATASET_VERSION --mode optimized --questions Q6"
make repeat ARGS="--dataset-version YOUR_DATASET_VERSION --questions Q10 --repeats 5 --mode both"
```

Evaluation may call paid model services depending on backend configuration and may freeze the active dataset under the existing evaluation protocol. Installation and normal startup never run evaluation automatically. See the [evaluation manual](backend-tiger-ai/docs/ten_question_evaluation.md). Reports stay under `backend-tiger-ai/reports/` and are excluded from Git by default.

## Documentation and deployment

- [Architecture](docs/architecture.md)
- [Configuration](docs/configuration.md)
- [Migration notes](docs/migration.md)
- [GitHub collaboration and publication](docs/github.md)
- [Detailed backend design](backend-tiger-ai/docs/design.md)
- [Frontend operations](front-tiger-ai/README.md)

The existing optional Compose files remain in the backend directory with their original build contexts, project name and volume identity. They describe the existing isolated development environment, not a newly configured production deployment. Local monorepo startup uses the existing PostgreSQL instance. See `backend-tiger-ai/README.md` before using Compose.

## License status

A distribution license has not yet been selected by the project owner. This migration does not grant a new license or publish the project. Before an open-source release, choose and add an appropriate `LICENSE` and verify rights for included third-party code and assets. See the [publication guide](docs/github.md).
