"""Future live adapter. Constructed only after an explicit operational switch."""

import asyncio
import logging
from datetime import datetime
import httpx
from data_etl.models import ResultPage
from data_etl.providers.base import SourceError

logger = logging.getLogger(__name__)


class DuneProvider:
    source = "dune"

    def __init__(self, settings, client: httpx.AsyncClient | None = None):
        settings.require_live_enabled()  # reject before creating any network client
        self.settings = settings
        self.client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(30, connect=5), follow_redirects=False, trust_env=False
        )
        self.executions = {}

    async def close(self):
        await self.client.aclose()

    async def _request(self, method, path, **kwargs):
        for attempt in range(3):
            try:
                response = await self.client.request(
                    method,
                    "https://api.dune.com/api/v1/" + path,
                    headers={"X-Dune-API-Key": self.settings.dune_api_key.get_secret_value()},
                    **kwargs,
                )
                if response.status_code == 429 or response.status_code >= 500:
                    if attempt == 2:
                        raise SourceError("DUNE_UNAVAILABLE")
                    await asyncio.sleep(min(2**attempt, 4))
                    continue
                response.raise_for_status()
                return response.json()
            except (httpx.RequestError, httpx.HTTPStatusError, ValueError) as exc:
                logger.warning("dune_request_failed error_type=%s", type(exc).__name__)
                if isinstance(exc, httpx.HTTPStatusError) or attempt == 2:
                    raise SourceError("DUNE_REQUEST_FAILED") from None
                await asyncio.sleep(min(2**attempt, 4))
        raise SourceError("DUNE_UNAVAILABLE")

    async def execute_query(self, query_key: str, as_of: datetime) -> str:
        if query_key not in self.settings.dune_query_ids:
            raise SourceError("query not registered")
        query_id = self.settings.dune_query_ids[query_key]
        result = await self._request(
            "POST", f"query/{query_id}/execute", json={"query_parameters": {"as_of": as_of.isoformat()}}
        )
        execution_id = result["execution_id"]
        self.executions[execution_id] = as_of
        return execution_id

    async def get_status(self, execution_id):
        result = await self._request("GET", f"execution/{execution_id}/status")
        state = result.get("state")
        if state == "QUERY_STATE_COMPLETED":
            return "completed"
        if state in {"QUERY_STATE_FAILED", "QUERY_STATE_CANCELLED", "QUERY_STATE_EXPIRED"}:
            raise SourceError("DUNE_EXECUTION_FAILED")
        return "running"

    async def get_results(self, execution_id, cursor=None, limit=100):
        result = await self._request(
            "GET", f"execution/{execution_id}/results", params={"offset": int(cursor or 0), "limit": limit}
        )
        data = result.get("result") or {}
        metadata = data.get("metadata") or {}
        if result.get("is_partial") or metadata.get("is_partial"):
            raise SourceError("partial results are not publishable")
        next_offset = result.get("next_offset")
        return ResultPage(
            execution_id=execution_id,
            as_of=self.executions[execution_id],
            total_rows=metadata["total_row_count"],
            rows=data.get("rows", []),
            next_cursor=str(next_offset) if next_offset is not None else None,
        )
