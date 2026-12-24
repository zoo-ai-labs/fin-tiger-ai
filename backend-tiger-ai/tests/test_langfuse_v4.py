"""v4 wire contract: no legacy links, exact time/usage preservation and read-back."""

# ruff: noqa: F811
import json
from types import SimpleNamespace

import httpx
import pytest

from smart_money_agent.langfuse_v4 import (
    V4Transport,
    experiment_context,
    make_context,
    publish_item,
    restoration_payload,
    unix_nanos,
)
from smart_money_agent.observability import observe
from test_observability import telemetry  # noqa: F401


def context():
    return make_context(
        "dataset-id",
        "item-id",
        "q6-baseline:1",
        metadata={"rag_mode": "baseline"},
        expected_output={"data": [1]},
        item_metadata={"case_id": "Q6"},
    )


def rows():
    base = {
        "traceId": "a" * 32,
        "startTime": "2026-11-24T11:32:29.600123456Z",
        "endTime": "2026-11-24T11:32:33.184123456Z",
        "environment": "dev",
        "level": "DEFAULT",
    }
    return [
        {
            **base,
            "id": "b" * 16,
            "name": "smart_money.request",
            "type": "SPAN",
            "parentObservationId": None,
            "input": {"message": "Q6"},
            "output": {"data": {"items": [1]}},
            "metadata": {"batch_id": "batch"},
        },
        {
            **base,
            "id": "c" * 16,
            "name": "llm.route",
            "type": "GENERATION",
            "parentObservationId": "b" * 16,
            "model": "jev",
            "usageDetails": {"input": 10, "output": 5, "total": 15},
            "costDetails": None,
        },
    ]


def test_timestamp_and_full_trace_preservation():
    source = rows()
    payload = restoration_payload(source, context(), "b" * 16)
    spans = payload["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert len(spans) == len(source)
    assert spans[0]["startTimeUnixNano"].endswith("600123456")
    assert unix_nanos("2026-11-24T19:32:29.600123456+08:00") == spans[0]["startTimeUnixNano"]
    for old, new in zip(source, spans):
        assert new["traceId"] == old["traceId"] and new["spanId"] == old["id"]
        assert new["startTimeUnixNano"] == unix_nanos(old["startTime"])
        assert new["endTimeUnixNano"] == unix_nanos(old["endTime"])
        attrs = {a["key"]: a["value"] for a in new["attributes"]}
        assert attrs["langfuse.experiment.item.root_observation_id"]["stringValue"] == "b" * 16
        assert attrs["langfuse.experiment.id"]["stringValue"] == context()["experiment_id"]
    assert spans[1]["parentSpanId"] == "b" * 16
    attrs = {a["key"]: a["value"] for a in spans[1]["attributes"]}
    assert json.loads(attrs["langfuse.observation.usage_details"]["stringValue"]) == source[1]["usageDetails"]
    assert "langfuse.observation.cost_details" not in attrs


def test_partial_trace_refused_and_zero_length_observation_preserved():
    source = rows()
    source[1]["parentObservationId"] = "d" * 16
    with pytest.raises(ValueError, match="IncompleteTraceParentGraph"):
        restoration_payload(source, context(), "b" * 16)
    source[1]["parentObservationId"] = "b" * 16
    source[1]["endTime"] = source[1]["startTime"]
    spans = restoration_payload(source, context(), "b" * 16)["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert spans[1]["startTimeUnixNano"] == spans[1]["endTimeUnixNano"]


async def test_native_all_spans_and_delayed_audit_event_have_v4_context(telemetry):
    audit, exporter = telemetry
    with experiment_context(context()):
        with audit.request():
            with observe("llm.route", as_type="generation"):
                audit.emit("request_completed")
                event = audit.queue.get_nowait()
                audit.queue.task_done()
    audit._send_lf(event)
    audit.lf.flush()
    spans = exporter.get_finished_spans()
    root = next(s for s in spans if s.name == "smart_money.request")
    for span in spans:
        attrs = span.attributes
        assert attrs["langfuse.experiment.id"] == context()["experiment_id"]
        assert attrs["langfuse.experiment.dataset.id"] == "dataset-id"
        assert attrs["langfuse.experiment.item.id"] == "item-id"
        assert attrs["langfuse.experiment.item.root_observation_id"] == f"{root.context.span_id:016x}"
    assert "langfuse.experiment.item.expected_output" in root.attributes
    assert (
        "langfuse.experiment.item.expected_output"
        not in next(s for s in spans if s.name == "llm.route").attributes
    )


class Wire:
    def __init__(self, visible=False):
        self.visible = visible
        self.posts = 0

    def trace(self, trace_id):
        return rows()

    def item(self, *args):
        return {"id": "b" * 16} if self.visible else None

    def ingest(self, payload):
        self.posts += 1
        self.visible = True


def test_recovery_requires_readback_and_second_call_does_not_reingest():
    wire = Wire()
    result = publish_item(None, context(), "a" * 32, "b" * 16, restore=True, transport=wire, wait_seconds=1)
    assert result["status"] == "verified" and wire.posts == 1
    publish_item(None, context(), "a" * 32, "b" * 16, restore=True, transport=wire, wait_seconds=0)
    assert wire.posts == 1
    wire = Wire()
    with pytest.raises(ValueError, match="ExperimentItemReadbackIncomplete"):
        publish_item(None, context(), "a" * 32, "b" * 16, transport=wire, wait_seconds=0)
    assert wire.posts == 0


def test_v4_http_contract_and_partial_ingestion_detection():
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path == "/api/public/experiment-items":
            assert request.url.params["fromStartTime"]
            return httpx.Response(200, json={"data": [{"traceId": "a" * 32, "experimentItemId": "item-id"}]})
        if request.method == "POST":
            assert request.headers["x-langfuse-ingestion-version"] == "4"
            return httpx.Response(200, json={"partialSuccess": {"rejectedSpans": "1"}})
        return httpx.Response(200, json={"data": rows(), "meta": {}})

    cfg = SimpleNamespace(
        langfuse_host="https://langfuse.test",
        langfuse_public_key="public",
        langfuse_secret_key=SimpleNamespace(get_secret_value=lambda: "secret"),
    )
    wire = V4Transport(cfg)
    wire.http.close()
    wire.http = httpx.Client(base_url=cfg.langfuse_host, transport=httpx.MockTransport(handler))
    try:
        assert len(wire.trace("a" * 32)) == 2
        assert wire.item(context(), "a" * 32, "b" * 16, "2026-11-24T00:00:00Z")
        with pytest.raises(ValueError, match="PartialObservationIngestion"):
            wire.ingest(restoration_payload(rows(), context(), "b" * 16))
        assert not any("dataset-run-items" in str(request.url) for request in requests)
    finally:
        wire.close()
