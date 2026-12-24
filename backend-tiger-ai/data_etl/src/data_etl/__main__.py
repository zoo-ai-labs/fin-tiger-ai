import argparse
import asyncio
import logging
import os
from datetime import datetime
from data_etl.pipeline import Pipeline
from data_etl.settings import EtlSettings
from data_etl.mcp_client import connect_local


async def run(args):
    settings = EtlSettings()
    env = dict(os.environ)
    # Explicitly propagate validated settings to the separate stdio server.
    env.update(
        {
            "ETL_DATABASE_DSN": settings.database_dsn.get_secret_value(),
            "ETL_SOURCE_MODE": settings.source_mode,
        }
    )
    if settings.mock_fixture_path is not None:
        env["ETL_MOCK_FIXTURE_PATH"] = str(settings.mock_fixture_path.resolve())
    async with connect_local(env) as provider:
        batch = await Pipeline(settings, provider).run(
            datetime.fromisoformat(args.as_of) if args.as_of else None
        )
    print(batch)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    parser = argparse.ArgumentParser(description="Publish a mock-first Solana metric snapshot via MCP")
    parser.add_argument("--as-of", help="midnight UTC ISO timestamp; default today UTC")
    args = parser.parse_args()
    try:
        asyncio.run(run(args))
    except Exception as exc:
        logging.error("etl_failed error_type=%s", type(exc).__name__)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
