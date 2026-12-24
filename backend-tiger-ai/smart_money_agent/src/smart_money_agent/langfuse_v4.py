"""Native v4 experiment attributes and lossless historical OTLP restoration."""

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta
import json
import re
import time
from uuid import NAMESPACE_URL, uuid5

import httpx
from opentelemetry import trace

_EXPERIMENT = ContextVar("smart_money_experiment_v4", default=None)


@contextmanager
def experiment_context(value):
    token = _EXPERIMENT.set(dict(value) if value else None)
    try:
        yield
    finally:
        _EXPERIMENT.reset(token)


def attributes(context, root_id, *, root=False):
    result = {
        "langfuse.experiment.id": context["experiment_id"],
        "langfuse.experiment.name": context["run_name"],
        "langfuse.experiment.dataset.id": context["dataset_id"],
        "langfuse.experiment.item.id": context["item_id"],
        "langfuse.experiment.item.root_observation_id": root_id,
        **{"langfuse.experiment.metadata." + k: serial(v) for k, v in context.get("metadata", {}).items()},
    }
    if root:
        result["langfuse.experiment.description"] = "实际Chatbot调用；JSON自动校验、文字待审核"
        result.update(
            {
                "langfuse.experiment.item.metadata." + k: serial(v)
                for k, v in context.get("item_metadata", {}).items()
            }
        )
        if context.get("expected_output") is not None:
            result["langfuse.experiment.item.expected_output"] = serial(context["expected_output"])
    return result


def serial(value):
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)


def apply_current(*, root=False):
    context = _EXPERIMENT.get()
    if not context:
        return
    span = trace.get_current_span()
    if root:
        context["root_id"] = f"{span.get_span_context().span_id:016x}"
    if context.get("root_id"):
        span.set_attributes(attributes(context, context["root_id"], root=root))


def current_attributes():
    context = _EXPERIMENT.get()
    return attributes(context, context["root_id"]) if context and context.get("root_id") else None


def make_context(dataset_id, item_id, run_name, *, metadata=None, expected_output=None, item_metadata=None):
    return {
        "experiment_id": uuid5(NAMESPACE_URL, "smart-money-v4:" + dataset_id + ":" + run_name).hex,
        "run_name": run_name,
        "dataset_id": dataset_id,
        "item_id": item_id,
        "metadata": metadata or {},
        "expected_output": expected_output,
        "item_metadata": item_metadata or {},
    }


def unix_nanos(value):
    """Preserve all timestamp digits; never round through float or datetime.microsecond."""
    matched = re.fullmatch(r"(.+?)(?:\.(\d{1,9}))?(Z|[+-]\d\d:\d\d)", value)
    if not matched:
        raise ValueError("InvalidObservationTimestamp")
    whole = datetime.fromisoformat(matched[1] + matched[3].replace("Z", "+00:00"))
    return str(int(whole.timestamp()) * 1_000_000_000 + int((matched[2] or "").ljust(9, "0")))


def any_value(value):
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value}
    return {"stringValue": serial(value)}


def restoration_payload(rows, context, root_id):
    """Only add experiment context, keeping original identity, timing, IO and usage."""
    ids = {row["id"] for row in rows}
    if root_id not in ids or len(ids) != len(rows):
        raise ValueError("MissingOrDuplicateRootObservations")
    spans = []
    for row in rows:
        if row["id"] != root_id and row.get("parentObservationId") and row["parentObservationId"] not in ids:
            raise ValueError("IncompleteTraceParentGraph")
        if not row.get("endTime"):
            raise ValueError("IncompleteObservation")
        if not re.fullmatch(r"[0-9a-f]{32}", row["traceId"]) or not re.fullmatch(r"[0-9a-f]{16}", row["id"]):
            raise ValueError("InvalidTraceIdentity")
        attrs = attributes(context, root_id, root=row["id"] == root_id)
        if row.get("isRootObservation") is not None:
            attrs["langfuse.internal.as_root"] = bool(row["isRootObservation"])
        mapping = {
            "type": "langfuse.observation.type",
            "level": "langfuse.observation.level",
            "statusMessage": "langfuse.observation.status_message",
            "input": "langfuse.observation.input",
            "output": "langfuse.observation.output",
            "model": "langfuse.observation.model.name",
            "modelParameters": "langfuse.observation.model.parameters",
            "usageDetails": "langfuse.observation.usage_details",
            "costDetails": "langfuse.observation.cost_details",
            "version": "langfuse.version",
            "environment": "langfuse.environment",
            "userId": "user.id",
            "sessionId": "session.id",
        }
        for key, attr in mapping.items():
            if row.get(key) is not None:
                value = row[key].lower() if key == "type" else row[key]
                attrs[attr] = serial(value) if isinstance(value, (dict, list)) else value
        for key, value in (row.get("metadata") or {}).items():
            attrs["langfuse.observation.metadata." + key] = serial(value)
        attrs["langfuse.trace.name"] = "smart_money.request"
        span = {
            "traceId": row["traceId"],
            "spanId": row["id"],
            "name": row["name"],
            "kind": 1,
            "startTimeUnixNano": unix_nanos(row["startTime"]),
            "endTimeUnixNano": unix_nanos(row["endTime"]),
            "attributes": [{"key": k, "value": any_value(v)} for k, v in attrs.items()],
            "status": {"code": 2 if row.get("level") == "ERROR" else 0},
        }
        if row.get("parentObservationId"):
            span["parentSpanId"] = row["parentObservationId"]
        spans.append(span)
    return {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [{"key": "service.name", "value": {"stringValue": "smart-money"}}]
                },
                "scopeSpans": [{"scope": {"name": "langfuse-sdk"}, "spans": spans}],
            }
        ]
    }


class V4Transport:
    def __init__(self, settings):
        self.http = httpx.Client(
            base_url=settings.langfuse_host,
            auth=(settings.langfuse_public_key, settings.langfuse_secret_key.get_secret_value()),
            timeout=15,
        )

    def close(self):
        self.http.close()

    def get(self, path, **params):
        result = self.http.get(path, params=params)
        result.raise_for_status()
        return result.json()

    def trace(self, trace_id):
        rows, cursor = [], None
        for _ in range(100):
            data = self.get(
                "/api/public/v2/observations",
                traceId=trace_id,
                limit=100,
                fields="basic,io,model,usage,metadata,metrics",
                **({"cursor": cursor} if cursor else {}),
            )
            rows.extend(data["data"])
            cursor = (data.get("meta") or {}).get("nextCursor") or (data.get("meta") or {}).get("cursor")
            if not cursor:
                return rows
        raise ValueError("TracePaginationBudgetExceeded")

    def item(self, context, trace_id, root_id, since):
        result = self.get(
            "/api/public/experiment-items",
            fromStartTime=since,
            limit=100,
            experimentId=context["experiment_id"],
            experimentItemId=context["item_id"],
            fields="core,io,dataset,scores",
        )
        return next(
            (
                row
                for row in result["data"]
                if row.get("traceId") == trace_id and row.get("experimentItemId") == context["item_id"]
            ),
            None,
        )

    def ingest(self, payload):
        result = self.http.post(
            "/api/public/otel/v1/traces", json=payload, headers={"x-langfuse-ingestion-version": "4"}
        )
        result.raise_for_status()
        if result.content and int(result.json().get("partialSuccess", {}).get("rejectedSpans", 0)):
            raise ValueError("PartialObservationIngestion")


def publish_item(settings, context, trace_id, root_id, *, restore=False, transport=None, wait_seconds=20):
    """Read-back is proof; HTTP 200 from the obsolete link API is never used."""
    own = transport is None
    transport = transport or V4Transport(settings)
    try:
        deadline = time.monotonic() + wait_seconds
        rows = transport.trace(trace_id)
        while not rows and time.monotonic() < deadline:
            time.sleep(0.5)
            rows = transport.trace(trace_id)
        if not rows:
            raise ValueError("TraceNotYetVisible")
        since = (
            datetime.fromisoformat(min(r["startTime"] for r in rows).replace("Z", "+00:00"))
            - timedelta(seconds=1)
        ).isoformat()
        item = transport.item(context, trace_id, root_id, since)
        if item is not None:
            return {
                "status": "verified",
                "experiment_id": context["experiment_id"],
                "observations": len(rows),
            }
        if restore:
            transport.ingest(restoration_payload(rows, context, root_id))
        while time.monotonic() < deadline:
            time.sleep(0.5)
            item = transport.item(context, trace_id, root_id, since)
            if item is not None:
                return {
                    "status": "verified",
                    "experiment_id": context["experiment_id"],
                    "observations": len(rows),
                }
        raise ValueError("ExperimentItemReadbackIncomplete")
    finally:
        if own:
            transport.close()
