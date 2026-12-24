"""Compose-only initial migration; its admin identity is never passed to runtime services."""

import asyncio
import os
import sys
from pathlib import Path
import psycopg
from psycopg import sql

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.bootstrap import bootstrap  # noqa: E402


async def main():
    dsn = os.environ["SM_MIGRATION_DSN"]
    # Existing migration grants each login only its own group role.
    await bootstrap(dsn, create_mock_logins=True)
    async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
        for group in ["reader", "etl", "session", "eval"]:
            password = os.environ["SM_" + group.upper() + "_PASSWORD"]
            if len(password) < 24:
                raise ValueError("Use generated development passwords (at least 24 characters)")
            await conn.execute(
                sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                    sql.Identifier("sm_mock_" + group), sql.Literal(password)
                )
            )
    print("Schema migration and separate development logins are ready.")


if __name__ == "__main__":
    asyncio.run(main())
