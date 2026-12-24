# Migration notes

Source mapping:

- Original `smart-money/` -> `backend-tiger-ai/`.
- Original `chatbot/` -> `front-tiger-ai/`.
- Product branding -> **FinTiger AI**; repository name -> `fin-tiger-ai`.

Original application source folders are preserved outside the new project. Python packages, CLI entry points, business calculations, API response contracts, database schema and historical dataset versions keep their original names. Published snapshots and gold answers are not rebuilt as part of migration.

Build output, logs and caches are excluded from the source migration. The local migration creates a new Python virtual environment in the final directory, reuses installed dependency versions through independent file copies, and reinstalls both local Python packages against their new source paths. Node dependencies are copied independently after checking installed package versions against the lockfile. Neither environment links back to either original application. For a fresh clone, install dependencies using the root setup commands. Existing private API/ETL/frontend configuration is copied locally with private permissions and excluded from Git. Historical backend reports and individual-assignment documents may be retained locally but are excluded from publication by default. Legacy documents can link to these local-only records.

Absolute development paths in operational documentation are updated for the new location; relative backend paths remain intact. The detailed design includes historical sections; use the root README for the current monorepo startup commands. The migration inventory records changed document paths and source-integrity checks without including private configuration contents.

Before comparing the original and migrated applications, use the same database batch, model settings, RAG mode and snapshot-expiry policy. Run one version at a time on ports 8000/5173. Never delete an occupied-port process automatically. The original directories remain the fallback.

The backend Compose project and volume names are preserved. Do not rename or delete its database volume merely to match the new product brand. The default local startup does not run Compose or database migrations.

Validation results are recorded in `docs/validation.md` after checks complete. Skipped database/live-model tests remain explicitly identified.
