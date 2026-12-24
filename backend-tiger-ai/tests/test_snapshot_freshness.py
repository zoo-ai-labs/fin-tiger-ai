"""Expiry is optional; snapshot identity, publication and time validity are not."""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from smart_money_agent import dataset_cli as ds
from smart_money_agent import eval_suite_cli as suite
from smart_money_agent import experiment_cli as experiments
from smart_money_agent.api import create_app
from smart_money_agent.errors import AgentError
from smart_money_agent.eval_config import evidence
from smart_money_agent.models import ChatRequest
from smart_money_agent.service import ChatService
from smart_money_agent.settings import Settings
from smart_money_agent.storage import Repository


def configuration(**updates):
    return Settings(_env_file=None, **{
        "reader_dsn": "postgresql://unused/db", "session_dsn": "postgresql://unused/db",
        "model_mode": "mock", "langfuse_enabled": False, "environment": "dev",
        "api_keys": {"test-key": "test-user"}, "ready_key": "test-ready", **updates,
    })


def snapshot_row(**updates):
    return {
        "batch_id": uuid4(), "status": "published", "revoked": False,
        "as_of": datetime(2020, 1, 1, tzinfo=timezone.utc),
        "not_future": True, "fresh": False, **updates,
    }


def repository(settings, rows):
    repo = Repository(SimpleNamespace(settings=settings))
    repo.select = AsyncMock(return_value=rows)
    return repo


def test_default_and_environment_file_priority(tmp_path, monkeypatch):
    key = "AGENT_SNAPSHOT_FRESHNESS_CHECK_ENABLED"
    monkeypatch.delenv(key, raising=False)
    assert configuration().snapshot_freshness_check_enabled is True
    path = tmp_path / ".env"
    path.write_text(key + "=false\n")
    settings = Settings(_env_file=path, reader_dsn="unused", session_dsn="unused")
    assert settings.snapshot_freshness_check_enabled is False
    monkeypatch.setenv(key, "true")
    settings = Settings(_env_file=path, reader_dsn="unused", session_dsn="unused")
    assert settings.snapshot_freshness_check_enabled is True


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("fresh", [True, False])
async def test_expiry_switch_preserves_original_snapshot(enabled, fresh):
    settings = configuration(snapshot_freshness_check_enabled=enabled)
    row = snapshot_row(fresh=fresh)
    repo = repository(settings, [row])
    if enabled and not fresh:
        with pytest.raises(AgentError) as error:
            await repo.snapshot()
        assert error.value.code == "DATA_STALE"
    else:
        assert await repo.snapshot() is row
        assert row["as_of"].year == 2020


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("fault", ["missing", "unpublished", "revoked", "future"])
async def test_invalid_snapshots_remain_rejected(enabled, fault):
    row = snapshot_row()
    if fault == "unpublished":
        row["status"] = "validated"
    elif fault == "revoked":
        row["revoked"] = True
    elif fault == "future":
        row["not_future"] = False
    repo = repository(configuration(snapshot_freshness_check_enabled=enabled), [] if fault == "missing" else [row])
    with pytest.raises(AgentError) as error:
        await repo.snapshot(str(row["batch_id"]))
    assert error.value.code == ("DATA_STALE" if fault == "future" else "DATA_NOT_READY")


@asynccontextmanager
async def unused_connection():
    yield SimpleNamespace(execute=AsyncMock())


@pytest.mark.parametrize("enabled,expected", [(True, 503), (False, 200)])
async def test_readiness_uses_the_same_policy(enabled, expected, monkeypatch):
    settings = configuration(snapshot_freshness_check_enabled=enabled)
    app = create_app(settings)
    for pool in (app.state.db.reader, app.state.db.session):
        monkeypatch.setattr(pool, "connection", unused_connection)
    repo = repository(settings, [snapshot_row()])
    app.state.service = SimpleNamespace(repository=repo)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://127.0.0.1") as client:
        response = await client.get("/health/ready", headers={"X-Service-Key": "test-ready"})
    assert response.status_code == expected
    body = response.json()
    assert body["checks"]["snapshot"] == ("error" if enabled else "ok")
    assert body["evaluation_config"]["snapshot_freshness_check_enabled"] is enabled


@pytest.mark.parametrize("enabled", [True, False])
async def test_cached_answers_cannot_bypass_snapshot_policy(enabled):
    settings = configuration(snapshot_freshness_check_enabled=enabled)
    service = ChatService(SimpleNamespace(settings=settings), settings, None, None, None)
    row = snapshot_row()
    service.repository = repository(settings, [row])
    request = ChatRequest(request_id=uuid4(), session_id=uuid4(), message="最近30天收益最高的钱包？")
    answer = {"status": "ok", "code": "OK", "scenario": "top_wallets", "meta": {"as_of": "2020-01-01"}}
    service.sessions = SimpleNamespace(
        lock=lambda *_: unused_connection(),
        begin=AsyncMock(return_value=({"batch_id": row["batch_id"], "response_payload": answer}, None)),
    )
    if enabled:
        with pytest.raises(AgentError) as error:
            await service._handle(request, "test-user")
        assert error.value.code == "DATA_STALE"
    else:
        actual, status = await service._handle(request, "test-user")
        assert actual is answer and status == 200


@pytest.mark.parametrize("entry", [suite.prepare, experiments.preflight])
@pytest.mark.parametrize("enabled", [True, False])
async def test_evaluation_uses_switch_without_disabling_other_checks(entry, enabled, monkeypatch):
    validation = AsyncMock(return_value={
        "automatic_valid": False,
        "checks": [{"name": "unchanged_market_facts", "passed": False}],
    })
    monkeypatch.setattr(ds, "validate", validation)
    settings = configuration(snapshot_freshness_check_enabled=enabled)
    with pytest.raises(ValueError, match="unchanged_market_facts"):
        await entry("unused", "fixed-dataset", settings)
    assert validation.await_args.kwargs["require_fresh"] is enabled


@pytest.mark.parametrize("require_fresh", [True, False])
@pytest.mark.parametrize("age", [Decimal("720"), Decimal("-1")])
async def test_dataset_age_and_future_checks_are_independent(require_fresh, age, monkeypatch):
    conn = SimpleNamespace(transaction=unused_connection, execute=AsyncMock())

    @asynccontextmanager
    async def connection():
        yield conn

    monkeypatch.setattr(ds, "connect", AsyncMock(side_effect=lambda *_: connection()))
    source = {"batch_id": str(uuid4()), "fingerprint": {}}
    row = {"case_id": "Q1", "ground_truth": {
        "format": ds.FORMAT, "source": source,
        "builder_config": {"short_wallet": "short", "long_wallet": "long", "minimum_closes": 20},
    }}

    async def select(_conn, query, params=None):
        if "FROM smart_money.eval_dataset" in query:
            return [row]
        if "extract(epoch" in query:
            return [{"age": age}]
        raise AssertionError("unexpected query")

    monkeypatch.setattr(ds, "select", select)
    monkeypatch.setattr(ds, "snapshot", AsyncMock(return_value={"batch_text": source["batch_id"], "as_of": "unused"}))
    monkeypatch.setattr(ds, "fingerprint", AsyncMock(return_value={}))
    monkeypatch.setattr(ds, "generate", AsyncMock(return_value=[]))
    result = await ds.validate("unused", "fixed-dataset", require_fresh=require_fresh)
    checks = {check["name"]: check["passed"] for check in result["checks"]}
    assert checks["snapshot_not_future"] is (age >= 0)
    assert checks["snapshot_freshness"] is (not require_fresh)
    # Disabling expiry must not make this deliberately incomplete dataset valid.
    assert not result["automatic_valid"]


def test_evaluation_records_policy_and_detects_configuration_changes():
    enabled = configuration(snapshot_freshness_check_enabled=True)
    disabled = configuration(snapshot_freshness_check_enabled=False)
    first, second = evidence(enabled), evidence(disabled)
    assert first["snapshot_freshness_check_enabled"] is True
    assert second["snapshot_freshness_check_enabled"] is False
    assert {k for k in first if first[k] != second[k]} == {"snapshot_freshness_check_enabled"}
