"""Offline-only MCP server. stdio is local IPC and exposes no unauthenticated HTTP port."""

import logging
from datetime import datetime
from mcp.server.fastmcp import FastMCP
from data_etl.settings import EtlSettings
from data_etl.providers.mock import MockDuneProvider
from data_etl.models import ResultPage
from pydantic import BaseModel


class ExecutionResponse(BaseModel):
    execution_id: str
    source: str


class StatusResponse(BaseModel):
    status: str


def create_server(settings=None, provider=None):
    settings = settings or EtlSettings()
    if provider is None:
        if settings.source_mode == "mock":
            provider = MockDuneProvider(settings.mock_fixture_path)
        else:
            from data_etl.providers.dune import DuneProvider

            provider = DuneProvider(settings)
    server = FastMCP("smart-money-offline")

    @server.tool()
    async def execute_query(query_key: str, as_of: datetime) -> ExecutionResponse:
        if query_key != "wallet_metrics":
            raise ValueError("unregistered query")
        return ExecutionResponse(
            execution_id=await provider.execute_query(query_key, as_of), source=provider.source
        )

    @server.tool()
    async def get_status(execution_id: str) -> StatusResponse:
        return StatusResponse(status=await provider.get_status(execution_id))

    @server.tool()
    async def get_results(execution_id: str, cursor: str | None = None, limit: int = 100) -> ResultPage:
        if not 1 <= limit <= 1000:
            raise ValueError("limit out of range")
        return await provider.get_results(execution_id, cursor, limit)

    return server


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    create_server().run(transport="stdio")
