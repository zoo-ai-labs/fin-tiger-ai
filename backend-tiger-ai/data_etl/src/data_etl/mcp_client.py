"""Validate MCP capabilities and results before treating source rows as input data."""

import sys
from contextlib import asynccontextmanager
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from data_etl.models import ResultPage
from data_etl.providers.base import SourceError


class McpProvider:
    def __init__(self, session):
        self.session = session
        self.source = "mock_dune"

    async def call(self, tool, args):
        result = await self.session.call_tool(tool, args)
        if result.isError or not result.structuredContent:
            raise SourceError("MCP_TOOL_FAILED")
        return result.structuredContent

    async def execute_query(self, query_key, as_of):
        result = await self.call("execute_query", {"query_key": query_key, "as_of": as_of.isoformat()})
        if result["source"] not in {"mock_dune", "dune"}:
            raise SourceError("unknown source")
        self.source = result["source"]
        return result["execution_id"]

    async def get_status(self, execution_id):
        return (await self.call("get_status", {"execution_id": execution_id}))["status"]

    async def get_results(self, execution_id, cursor, limit):
        return ResultPage.model_validate(
            await self.call("get_results", {"execution_id": execution_id, "cursor": cursor, "limit": limit})
        )


@asynccontextmanager
async def connect_local(env=None):
    params = StdioServerParameters(command=sys.executable, args=["-m", "data_etl.mcp_server"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            if {t.name for t in tools.tools} != {"execute_query", "get_status", "get_results"}:
                raise SourceError("unexpected MCP capability registry")
            yield McpProvider(session)
