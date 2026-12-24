from typing import Protocol
from datetime import datetime
from data_etl.models import ResultPage


class SourceError(RuntimeError):
    pass


class SourceProvider(Protocol):
    source: str

    async def execute_query(self, query_key: str, as_of: datetime) -> str: ...
    async def get_status(self, execution_id: str) -> str: ...
    async def get_results(self, execution_id: str, cursor: str | None, limit: int) -> ResultPage: ...
