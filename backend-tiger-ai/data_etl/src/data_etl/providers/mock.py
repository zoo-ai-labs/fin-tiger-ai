"""Deterministic synthetic data. This provider imports no network client."""

import json
from datetime import datetime
from importlib.resources import files
from uuid import uuid4
from data_etl.models import ResultPage
from data_etl.providers.base import SourceError


class MockDuneProvider:
    source = "mock_dune"

    def __init__(self, fixture_path=None):
        path = fixture_path or files("data_etl").joinpath("fixtures/wallets.json")
        self.rows = json.loads(path.read_text())
        self.executions = {}

    async def execute_query(self, query_key: str, as_of: datetime) -> str:
        if query_key != "wallet_metrics":
            raise SourceError("query not registered")
        execution_id = "mock-" + str(uuid4())
        self.executions[execution_id] = as_of
        return execution_id

    async def get_status(self, execution_id):
        if execution_id not in self.executions:
            raise SourceError("unknown execution")
        return "completed"

    async def get_results(self, execution_id, cursor=None, limit=100):
        if execution_id not in self.executions:
            raise SourceError("unknown execution")
        offset = int(cursor or 0)
        if offset < 0 or not 1 <= limit <= 1000:
            raise SourceError("invalid pagination")
        rows = self.rows[offset : offset + limit]
        end = offset + len(rows)
        return ResultPage(
            execution_id=execution_id,
            as_of=self.executions[execution_id],
            total_rows=len(self.rows),
            rows=rows,
            next_cursor=str(end) if end < len(self.rows) else None,
        )
