"""阶段3（11.5.1）：数据校验、原子发布与失败回滚。
阅读链路：database fixture → Pipeline.run → _fetch/WalletAggregate
→ _publish → validate_features.sql/build_vectors.sql/quality.sql → active_snapshot。
MockDuneProvider 只替代外部数据源；使用 database 的用例实际写 PostgreSQL。
"""

from copy import deepcopy
from datetime import datetime, timezone, date
from importlib.resources import files
import pytest
import psycopg
from pydantic import ValidationError
from data_etl.pipeline import Pipeline
from data_etl.settings import EtlSettings
from fixture_data import RegressionDuneProvider as MockDuneProvider
from data_etl.providers.dune import DuneProvider
from data_etl.providers.base import SourceError
from data_etl.models import WalletAggregate
from data_etl.mcp_client import connect_local


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"source_mode": "dune"},
        {"allow_live_dune": True},
        {
            "allow_live_dune": True,
            "live_not_before": date(2099, 11, 12),
            "dune_api_key": "dummy",
            "dune_query_ids": {"wallet_metrics": 1},
            "dune_sql_hash": "abc",
        },
    ],
)
def test_live_dune_disabled_before_any_http(kwargs):
    with pytest.raises(ValueError):
        DuneProvider(EtlSettings(database_dsn="dummy", **kwargs))


def test_date_is_never_automatic_live_switch():
    with pytest.raises(ValueError):
        EtlSettings(database_dsn="dummy").require_live_enabled(date(2099, 1, 1))


@pytest.mark.parametrize(
    "field,value",
    [
        ("realized_pnl_sol", "NaN"),
        ("invested_capital_sol", "-1"),
        ("trade_count", True),
        ("winning_closes", 1000000),
        ("wallet_address", "0x" + "a" * 40),
        ("window_days", 90),
        ("token_count", 100000),
    ],
)
def test_source_contract_rejects_bad_data(field, value):
    row = deepcopy(MockDuneProvider().rows[0])
    row[field] = value
    with pytest.raises(ValidationError):
        WalletAggregate.model_validate(row)


async def test_publish_idempotent_and_immutable_snapshot(database):
    settings = EtlSettings(database_dsn=database["role"]("etl"), page_size=3)
    a = await Pipeline(settings, MockDuneProvider()).run()
    b = await Pipeline(settings, MockDuneProvider()).run()
    assert a == b == database["batch"]
    async with await psycopg.AsyncConnection.connect(database["admin"]) as conn:
        row = await (
            await conn.execute(
                "SELECT status,quality_report FROM smart_money.data_batches WHERE batch_id=%s", (a,)
            )
        ).fetchone()
        assert row[0] == "published" and row[1]["vector_coverage"] != "0"
        assert len(row[1]["scaler"]) == 32


class BrokenPages(MockDuneProvider):
    mode = "loop"

    async def get_results(self, execution_id, cursor=None, limit=100):
        page = await super().get_results(execution_id, cursor, 2)
        if self.mode == "partial":
            page.complete = False
        elif self.mode == "count":
            page.total_rows = 999
        elif self.mode == "loop":
            page.next_cursor = "2"
        return page


@pytest.mark.parametrize("mode", ["partial", "count", "loop", "duplicate", "invalid"])
async def test_bad_source_cannot_change_active_snapshot(database, mode):
    provider = BrokenPages() if mode in {"partial", "count", "loop"} else MockDuneProvider()
    provider.mode = mode
    if mode == "duplicate":
        provider.rows.append(deepcopy(provider.rows[0]))
    if mode == "invalid":
        provider.rows[0]["realized_pnl_sol"] = "NaN"
    with pytest.raises((SourceError, ValidationError)):
        await Pipeline(EtlSettings(database_dsn=database["role"]("etl"), max_pages=20), provider).run()
    async with await psycopg.AsyncConnection.connect(database["admin"]) as conn:
        assert (
            str(
                (await (await conn.execute("SELECT batch_id FROM smart_money.active_snapshot")).fetchone())[0]
            )
            == database["batch"]
        )
        assert (await (await conn.execute("SELECT count(*) FROM smart_money.data_batches")).fetchone())[
            0
        ] == 1


async def test_sql_failure_rolls_back_batch_and_pointer(database):
    provider = MockDuneProvider()
    provider.rows[0]["realized_pnl_sol"] = "421"
    provider.rows[0]["features"] = {"vector_inputs": None, "missing_reasons": ["TEST_FAULT"]}
    settings = EtlSettings(database_dsn=database["role"]("etl"), feature_version="")
    # A genuine database fault after inserts must roll back the whole publication.
    async with await psycopg.AsyncConnection.connect(database["admin"], autocommit=True) as conn:
        await conn.execute(
            "CREATE FUNCTION smart_money.test_fail_publish() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN IF NEW.realized_pnl_sol=421 THEN RAISE EXCEPTION 'fixture fault'; END IF; RETURN NEW; END $$"
        )
        await conn.execute(
            "CREATE TRIGGER fixture_failure BEFORE INSERT ON smart_money.wallet_metrics FOR EACH ROW EXECUTE FUNCTION smart_money.test_fail_publish()"
        )
    try:
        with pytest.raises(psycopg.Error):
            await Pipeline(settings, provider).run()
    finally:
        async with await psycopg.AsyncConnection.connect(database["admin"], autocommit=True) as conn:
            await conn.execute("DROP TRIGGER fixture_failure ON smart_money.wallet_metrics")
            await conn.execute("DROP FUNCTION smart_money.test_fail_publish()")
    async with await psycopg.AsyncConnection.connect(database["admin"]) as conn:
        assert (await (await conn.execute("SELECT count(*) FROM smart_money.data_batches")).fetchone())[
            0
        ] == 1


async def test_real_mcp_stdio_contract_no_external_source(database):
    env = {
        "ETL_DATABASE_DSN": database["role"]("etl"),
        "ETL_SOURCE_MODE": "mock",
        "ETL_MOCK_FIXTURE_PATH": str(files("data_etl").joinpath("fixtures/wallets_legacy_v1.json")),
    }
    async with connect_local(env) as provider:
        asof = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        execution = await provider.execute_query("wallet_metrics", asof)
        assert provider.source == "mock_dune" and await provider.get_status(execution) == "completed"
        page = await provider.get_results(execution, None, 3)
        assert len(page.rows) == 3 and page.total_rows == 27 and page.next_cursor == "3"
        with pytest.raises(SourceError):
            await provider.execute_query("arbitrary_sql", asof)


async def test_feature_consistency_is_sql_validated(database):
    provider = MockDuneProvider()
    provider.rows[0]["features"]["vector_inputs"][8] = "0.99"
    with pytest.raises(SourceError, match="inconsistent"):
        await Pipeline(EtlSettings(database_dsn=database["role"]("etl")), provider).run()


async def test_mock_source_performs_no_http(database, monkeypatch):
    import httpx

    async def forbidden_network(*args, **kwargs):
        raise AssertionError("Mock ETL must never make HTTP requests")

    monkeypatch.setattr(httpx.AsyncClient, "request", forbidden_network)
    batch = await Pipeline(EtlSettings(database_dsn=database["role"]("etl")), MockDuneProvider()).run()
    assert batch == database["batch"]
