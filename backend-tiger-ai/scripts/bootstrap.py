"""Initialize only smart_money; default owner mode creates no cluster roles.

Reuse installed pgvector in the shared database. Extension installation and
separate restricted roles require explicit administrator/test options.
Existing legacy schemas/data and shared public privileges are never migrated.
"""

import argparse
import asyncio
import logging
import os
from pathlib import Path
import psycopg
from psycopg import sql
from dotenv import dotenv_values
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parents[1]
logger = logging.getLogger(__name__)
SCHEMA_VERSION = 1


async def bootstrap(dsn, create_mock_logins=False, *, restricted_roles=False, install_vector=False):
    logger.info("schema_initialize_started schema=smart_money mock_logins=%s", create_mock_logins)
    async with await psycopg.AsyncConnection.connect(dsn, autocommit=True, row_factory=dict_row) as conn:
        extension = await (
            await conn.execute(
                "SELECT n.nspname FROM pg_extension e JOIN pg_namespace n ON n.oid=e.extnamespace "
                "WHERE e.extname='vector'"
            )
        ).fetchone()
        if extension is None:
            if not (install_vector or create_mock_logins):
                raise ValueError("pgvector is not installed; ask the database administrator to install it")
            # Shared extension installation is an explicit administrator/test action.
            await conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
            extension = await (
                await conn.execute(
                    "SELECT n.nspname FROM pg_extension e JOIN pg_namespace n ON n.oid=e.extnamespace "
                    "WHERE e.extname='vector'"
                )
            ).fetchone()
        # Quoted catalog identifiers resolve vector types/functions without relocating the extension.
        await conn.execute(
            sql.SQL("SET search_path TO pg_catalog, smart_money, {}").format(
                sql.Identifier(extension["nspname"])
            )
        )
        version_table = await (
            await conn.execute("SELECT to_regclass('smart_money.smart_money_schema_version') AS v")
        ).fetchone()
        if version_table["v"] is None:
            async with conn.transaction():
                await conn.execute((ROOT / "database/current/001_schema.sql").read_text())
        else:
            versions = await (
                await conn.execute("SELECT version FROM smart_money.smart_money_schema_version")
            ).fetchall()
            if [row["version"] for row in versions] != [SCHEMA_VERSION]:
                raise ValueError("unsupported smart_money schema version; explicit migration required")
        if restricted_roles or create_mock_logins:
            await conn.execute((ROOT / "database/current/002_roles.sql").read_text())
        if create_mock_logins:
            for group in ["reader", "etl", "session", "eval"]:
                login = "sm_mock_" + group
                exists = await (
                    await conn.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (login,))
                ).fetchone()
                if not exists:
                    await conn.execute(sql.SQL("CREATE ROLE {} LOGIN").format(sql.Identifier(login)))
                await conn.execute(
                    sql.SQL("GRANT {} TO {}").format(sql.Identifier("sm_" + group), sql.Identifier(login))
                )
    logger.info("schema_initialize_completed schema=smart_money version=%s", SCHEMA_VERSION)


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    parser = argparse.ArgumentParser(description="Initialize only the smart_money product schema")
    parser.add_argument("--dsn", help="DSN; omit to read ETL_DATABASE_DSN from --env-file")
    parser.add_argument("--env-file", type=Path, default=ROOT / "data_etl/.env")
    parser.add_argument("--mock-logins", action="store_true", help="admin-only isolated test/dev logins")
    parser.add_argument("--restricted-roles", action="store_true", help="admin-only group role grants")
    parser.add_argument(
        "--install-vector", action="store_true", help="admin-only install pgvector if missing"
    )
    args = parser.parse_args()
    dsn = args.dsn or os.environ.get("SM_MIGRATION_DSN") or os.environ.get("ETL_DATABASE_DSN")
    if not dsn:
        dsn = dotenv_values(args.env_file).get("ETL_DATABASE_DSN")
    if not dsn:
        parser.error("provide --dsn or configure ETL_DATABASE_DSN in --env-file")
    try:
        asyncio.run(
            bootstrap(
                dsn,
                args.mock_logins,
                restricted_roles=args.restricted_roles,
                install_vector=args.install_vector,
            )
        )
    except Exception as exc:
        logger.error("schema_initialize_failed error_type=%s", type(exc).__name__)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
