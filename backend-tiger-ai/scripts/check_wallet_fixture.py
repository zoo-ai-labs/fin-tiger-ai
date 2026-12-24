"""Read-only audit of the configured smart_money snapshot against wallets.json.

No API keys, passwords, raw DSNs or wallet records are printed. No DDL/DML is run.
"""

import argparse
import asyncio
from collections import Counter
import hashlib
from importlib.resources import files
import json
import os
from pathlib import Path

from dotenv import dotenv_values
import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from data_etl.models import WalletAggregate
from data_etl.settings import EtlSettings

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_FIXTURE = ROOT / "data_etl/src/data_etl/fixtures/wallets.json"


async def audit(args):
    fixture = args.fixture.resolve()
    source_rows = [WalletAggregate.model_validate(row) for row in json.loads(fixture.read_text())]
    expected = {(r.wallet_address, r.window_days): r for r in source_rows}
    config = EtlSettings(_env_file=args.env_file)
    api_env = ROOT / "smart_money_agent/.env"
    if not api_env.exists():
        api_env = ROOT / ".env"
    api_config = dotenv_values(api_env)
    max_age = int(
        os.environ.get("AGENT_DATA_MAX_AGE_HOURS") or api_config.get("AGENT_DATA_MAX_AGE_HOURS") or 24
    )
    result = {
        "fixture": str(fixture),
        "fixture_sha256": hashlib.sha256(fixture.read_bytes()).hexdigest(),
        "fixture_rows": len(source_rows),
        "fixture_wallets": len({r.wallet_address for r in source_rows}),
        "fixture_windows": dict(Counter(r.window_days for r in source_rows)),
        "checks": {"unique_fixture_keys": len(expected) == len(source_rows)},
    }
    options = "-c default_transaction_read_only=on -c statement_timeout=20000 -c timezone=UTC -c search_path=pg_catalog,smart_money,public"
    async with await psycopg.AsyncConnection.connect(
        config.database_dsn.get_secret_value(), connect_timeout=5, row_factory=dict_row, options=options
    ) as conn:
        result["database"] = await (
            await conn.execute(
                "SELECT current_database() AS name,current_user AS db_user,inet_server_addr()::text AS server_address,inet_server_port() AS port"
            )
        ).fetchone()
        batch = await (
            await conn.execute(
                "SELECT b.batch_id,b.source,b.as_of,b.status,b.revoked,b.metric_version,b.feature_version,b.source_hash,b.quality_report,"
                "(b.as_of<=now() AND b.as_of>=now()-make_interval(hours => %s)) AS fresh "
                "FROM smart_money.data_batches b WHERE b.batch_id=coalesce(%s::uuid,"
                "(SELECT batch_id FROM smart_money.active_snapshot WHERE singleton))",
                (max_age, args.batch_id),
            )
        ).fetchone()
        if not batch:
            result["checks"]["snapshot_exists"] = False
            return result
        result["snapshot"] = {k: v for k, v in batch.items() if k != "quality_report"}
        batch_id = batch["batch_id"]
        params = {"batch_id": batch_id, "feature_version": batch["feature_version"]}
        active = await (
            await conn.execute("SELECT batch_id FROM smart_money.active_snapshot WHERE singleton")
        ).fetchone()
        result["checks"].update(
            snapshot_published=batch["status"] == "published" and not batch["revoked"],
            snapshot_fresh=batch["fresh"],
            snapshot_active=bool(active) and active["batch_id"] == batch_id,
            source_is_mock=batch["source"] == "mock_dune",
            metric_version_matches=batch["metric_version"] == config.metric_version,
            feature_version_matches=batch["feature_version"] == config.feature_version,
        )
        columns = sql.SQL(",").join(sql.Identifier(k) for k in WalletAggregate.model_fields)
        rows = await (
            await conn.execute(
                sql.SQL("SELECT {} FROM smart_money.wallet_metrics WHERE batch_id=%s").format(columns),
                (batch_id,),
            )
        ).fetchall()
        observed = {(r["wallet_address"], r["window_days"]): WalletAggregate.model_validate(r) for r in rows}
        missing = set(expected) - set(observed)
        extra = set(observed) - set(expected)
        mismatch_fields = Counter()
        for key in set(expected) & set(observed):
            for field in WalletAggregate.model_fields:
                if getattr(expected[key], field) != getattr(observed[key], field):
                    mismatch_fields[field] += 1
        result["metrics"] = {
            "rows": len(rows),
            "wallets": len({r["wallet_address"] for r in rows}),
            "windows": dict(Counter(r["window_days"] for r in rows)),
            "eligible_rows": sum(r["eligible"] for r in rows),
            "missing_records": len(missing),
            "extra_records": len(extra),
            "mismatched_fields": dict(mismatch_fields),
        }
        result["checks"].update(
            metric_count_matches=len(rows) == len(source_rows),
            all_source_fields_match=not missing and not extra and not mismatch_fields,
        )
        invalid = await (
            await conn.execute(files("data_etl").joinpath("sql/validate_features.sql").read_text(), params)
        ).fetchone()
        result["checks"]["features_consistent_with_metrics"] = invalid["invalid_rows"] == 0
        vector_stats = await (
            await conn.execute(
                "SELECT count(*) AS rows,count(*) FILTER(WHERE NOT trusted OR feature_version<>%(feature_version)s "
                "OR vector_dims(behavior_vector)<>16 OR abs(vector_norm(behavior_vector)-1)>0.00001) AS invalid_vectors "
                "FROM smart_money.wallet_vectors WHERE batch_id=%(batch_id)s",
                params,
            )
        ).fetchone()
        # Recompute current ETL geometry as a SELECT; do not execute its INSERT.
        prefix, sep, _ = (
            files("data_etl")
            .joinpath("sql/build_vectors.sql")
            .read_text()
            .partition("INSERT INTO smart_money.wallet_vectors")
        )
        if not sep:
            raise ValueError("ETL vector validation query unavailable")
        geometry = await (
            await conn.execute(
                prefix
                + """
        , expected_vectors AS (
          SELECT m.wallet_address,m.window_days,l2_normalize(v.v) AS vector,m.terms
          FROM vectors v JOIN docs m USING(wallet_address,window_days) WHERE vector_norm(v.v)>0
        ), actual AS (SELECT * FROM smart_money.wallet_vectors WHERE batch_id=%(batch_id)s)
        SELECT count(*) FILTER(WHERE e.wallet_address IS NOT NULL) AS expected_vectors,
          count(*) FILTER(WHERE e.wallet_address IS NOT NULL AND a.wallet_address IS NULL) AS missing_vectors,
          count(*) FILTER(WHERE e.wallet_address IS NULL) AS extra_vectors,
          count(*) FILTER(WHERE e.wallet_address IS NOT NULL AND a.wallet_address IS NOT NULL AND (
            (e.vector <-> a.behavior_vector)>0.000001 OR e.terms<>a.document_terms
            OR array_to_string(e.terms,' ')<>a.document_text)) AS mismatched_vectors
        FROM expected_vectors e FULL JOIN actual a USING(wallet_address,window_days)
        """,
                params,
            )
        ).fetchone()
        result["vectors"] = {**vector_stats, **geometry}
        result["checks"]["vectors_match_current_etl"] = vector_stats["invalid_vectors"] == 0 and all(
            geometry[key] == 0 for key in ("missing_vectors", "extra_vectors", "mismatched_vectors")
        )
        result["checks"]["vector_count_matches"] = vector_stats["rows"] == geometry["expected_vectors"]
        coverage = await (
            await conn.execute(
                "SELECT count(*) AS metrics_without_vectors,count(*) FILTER(WHERE m.eligible AND NOT m.is_blocked) AS eligible_without_vectors,"
                "count(*) FILTER(WHERE m.eligible AND NOT m.is_blocked AND jsonb_typeof(m.features->'vector_inputs')='array') AS eligible_complete_without_vectors "
                "FROM smart_money.wallet_metrics m LEFT JOIN smart_money.wallet_vectors v USING(batch_id,wallet_address,window_days) "
                "WHERE m.batch_id=%s AND v.wallet_address IS NULL",
                (batch_id,),
            )
        ).fetchone()
        result["coverage"] = coverage
        quality = batch["quality_report"]
        scaler = quality.get("scaler", [])
        expected_axes = {(r.window_days, i) for r in source_rows for i in range(1, 17)}
        result["checks"]["scaler_axes_complete"] = (
            len(scaler) == len(expected_axes)
            and {(x["window_days"], x["axis"]) for x in scaler} == expected_axes
        )
        result["checks"]["quality_report_matches"] = all(
            quality.get(k) == v
            for k, v in {
                "metric_rows": len(rows),
                "wallets": result["metrics"]["wallets"],
                "eligible_rows": result["metrics"]["eligible_rows"],
                "vector_rows": vector_stats["rows"],
            }.items()
        )
        result["quality_report"] = {k: v for k, v in quality.items() if k != "scaler"}
        result["scaler_entries"] = len(scaler)
        result["batch_count"] = (
            await (await conn.execute("SELECT count(*) AS n FROM smart_money.data_batches")).fetchone()
        )["n"]
        api_dsn = os.environ.get("AGENT_READER_DSN") or api_config.get("AGENT_READER_DSN")
        if api_dsn:
            async with await psycopg.AsyncConnection.connect(
                api_dsn, connect_timeout=5, row_factory=dict_row, options=options
            ) as api:
                target = await (
                    await api.execute(
                        "SELECT current_database() AS name,inet_server_addr()::text AS server_address,inet_server_port() AS port"
                    )
                ).fetchone()
                api_active = await (
                    await api.execute("SELECT batch_id FROM smart_money.active_snapshot WHERE singleton")
                ).fetchone()
                result["checks"]["api_database_matches_etl"] = all(
                    target[k] == result["database"][k] for k in target
                )
                result["checks"]["api_reads_same_active_snapshot"] = (
                    bool(api_active) and api_active["batch_id"] == batch_id
                )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=ROOT / "data_etl/.env")
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE)
    parser.add_argument("--batch-id", help="optional published batch UUID; defaults to active snapshot")
    parser.add_argument("--report", type=Path, help="save sanitized JSON audit report")
    args = parser.parse_args()
    try:
        result = asyncio.run(audit(args))
        result["passed"] = all(result["checks"].values())
    except Exception as exc:
        result = {
            "passed": False,
            "error_type": type(exc).__name__,
            "sqlstate": getattr(exc, "sqlstate", None),
        }
    output = json.dumps(result, ensure_ascii=False, indent=2, default=str) + "\n"
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(output)
    print(output, end="")
    raise SystemExit(0 if result["passed"] else 1)


if __name__ == "__main__":
    main()
