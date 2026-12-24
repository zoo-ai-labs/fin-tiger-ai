# FinTiger AI architecture

```text
React chat UI (front-tiger-ai, port 5173)
    -> Node/Vite same-origin /v1/chat forwarding
    -> FastAPI and the existing single Agent (backend-tiger-ai, port 8000)
    -> authorised SQL/pgvector queries in PostgreSQL
    -> evidence validation and constrained model-assisted explanations
    -> structured response to the UI

ETL -> validated versioned snapshots in PostgreSQL
Backend/evaluation -> optional Langfuse traces and experiment records
```

The integration changes source organisation, launch paths and visible branding. Internal Python packages, the /v1/chat contract, database schema and snapshot/dataset identities remain compatible. Two application processes remain independently runnable.

Root scripts orchestrate application processes; `backend-tiger-ai/scripts/` retains database and maintenance utilities. Root documentation covers the product, while the original detailed design and operating references remain in `backend-tiger-ai/docs/`.

The frontend `server/` directory is part of the application. It injects the backend application API key server-side. Production frontend delivery requires `server/`, the built `dist/` and package metadata; publishing browser assets alone does not reproduce this forwarding design.
