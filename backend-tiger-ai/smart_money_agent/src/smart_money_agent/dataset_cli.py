"""Offline SQL-backed thirteen-question dataset builder. Writes only eval_dataset."""
from __future__ import annotations

import argparse
import asyncio
from decimal import Decimal, InvalidOperation
import hashlib
from importlib.resources import files
import json
import os
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

from dotenv import dotenv_values
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from smart_money_agent.evaluation import Case, Expected, Turn
from smart_money_agent.metric_definitions import definition_data, GLOSSARY_SOURCE
from smart_money_agent.models import validate_address
from smart_money_agent.responses import ChatResponse, Meta, envelope
from smart_money_agent.routing import UNKNOWN
from smart_money_agent import questions
from smart_money_agent.locales import configured_locale
from smart_money_agent.i18n import localized
from smart_money_agent.dataset_comparison_reference import reference_comparison, reference_representatives

FORMAT = "thirteen-question-sql-dataset-v2"
ORACLE_VERSION = "thirteen-question-reference-v2"
SHORT = questions.SHORT_WALLET
LONG = questions.STEADY_WALLET
MANUAL_IDS = ["Q7", "Q13"]


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def sql_text(name):
    return files("smart_money_agent").joinpath("sql/" + name).read_text()


def oracle_hash():
    names = ["dataset_rank.sql", "dataset_metrics.sql", "dataset_diversity.sql", "dataset_diversity_mmr_pairs.sql", "metrics4_ctes.sql", "dataset_views.sql", "dataset_metric_differences.sql", "dataset_diversity4_pairs.sql", "dataset_diversity4_pool.sql"]
    return digest({**{n: sql_text(n) for n in names}, "version": ORACLE_VERSION,
                   "comparison_selection": files("smart_money_agent").joinpath("dataset_comparison_reference.py").read_text()})


def definitions(short=SHORT, long=LONG, *, locale=None):
    locale = configured_locale(locale)
    validate_address(short)
    validate_address(long)
    return [
        ("Q1", "top_wallets", "rank_query", 30, 8, questions.q1(locale=locale)),
        ("Q2", "top_wallets", "rank_query", 180, 8, questions.q2(locale=locale)),
        ("Q3", "top_win_rate", "rank_query", 30, 3, questions.q3(locale=locale)),
        ("Q4", "similar_short", "similar_wallet", 30, 2, questions.q4(short, locale=locale)),
        ("Q5", "similar_long", "similar_wallet", 180, 5, questions.q5(long, locale=locale)),
        ("Q6", "diverse_wallets", "similar_wallet", 30, 5, questions.q6(locale=locale)),
        ("Q7", "metric_definitions", "metric_explain", None, 4, questions.q7(locale=locale)),
        ("Q8", "similar_multi_view", "similar_wallet", 30, 5, questions.q8(short, locale=locale)),
        ("Q9", "similar_per_metric", "similar_wallet", 30, 12, questions.q9(short, locale=locale)),
        ("Q10", "max_diverse_wallets", "similar_wallet", 30, 5, questions.q10(locale=locale)),
        ("Q11", "wallet_profile", "wallet_evaluate", 180, 1, questions.q11(long, locale=locale)),
        ("Q12", "filtered_watchlist", "rank_query", 30, 10, questions.q12(locale=locale)),
        ("Q13", "unknown", "unknown", None, 0, questions.q13(locale=locale)),
    ]


async def select(conn, query, params=None):
    return await (await conn.execute(query, params)).fetchall()


async def snapshot(conn, batch_id=None):
    if batch_id:
        UUID(str(batch_id))
        rows = await select(conn, "SELECT *,batch_id::text AS batch_text FROM smart_money.data_batches WHERE batch_id=%s", (batch_id,))
    else:
        rows = await select(conn, "SELECT b.*,b.batch_id::text AS batch_text FROM smart_money.data_batches b JOIN smart_money.active_snapshot a USING(batch_id)")
    if not rows or rows[0]["status"] != "published" or rows[0]["revoked"]:
        raise ValueError("a published, non-revoked snapshot is required")
    return rows[0]


async def fingerprint(conn, batch):
    rows = await select(conn, """SELECT
      (SELECT md5(coalesce(string_agg(row_to_json(m)::text,E'\\n' ORDER BY wallet_address,window_days),''))
       FROM smart_money.wallet_metrics m WHERE batch_id=%(batch)s) AS metrics,
      (SELECT md5(coalesce(string_agg(row_to_json(v)::text,E'\\n' ORDER BY wallet_address,window_days),''))
       FROM smart_money.wallet_vectors v WHERE batch_id=%(batch)s) AS vectors""", {"batch": batch})
    return rows[0]


def metrics(row):
    address = row["wallet_address"]
    return {"wallet_address": address, "explorer_url": "https://explorer.solana.com/address/" + address,
            "pnl_sol": row["pnl_sol"], "roi": row["roi_text"], "win_rate": row["win_rate_text"],
            "trade_count": row["trade_count"], "evidence_id": row["evidence_id"]}


async def reference(conn, spec, source, config):
    qid, scenario, intent, window, limit, message = spec
    batch = source["batch_id"]
    params = {"batch_id": batch, "window_days": window, "limit": limit,
              "feature_version": source["feature_version"],
              "ranking": "profit", "per_metric_limit": 3 if qid == "Q9" else 1, "wallet_address": config["short_wallet"] if qid in {"Q4", "Q8", "Q9"} else config["long_wallet"]}
    data, constraints = None, {}
    status, code = "ok", "OK"
    if qid in {"Q1", "Q2", "Q3", "Q12"}:
        params["ranking"] = "win_rate" if qid == "Q3" else "watchlist" if qid == "Q12" else "profit"
        rows = await select(conn, sql_text("dataset_rank.sql"), params)
        items = []
        for row in rows:
            item = {**metrics(row), "rank": row["rank"], "risk_codes": ["HISTORICAL_NOT_PREDICTIVE"]}
            if qid == "Q12":
                item["reasons"] = ["CURRENT_SNAPSHOT", "PNL_POSITIVE", "WIN_RATE_GT_70_PERCENT", "TRADE_COUNT_GTE_2"]
            else:
                item.update(closed_trades=row["closed_trades"], token_count=row["token_count"], data_coverage=row["coverage_text"], reasons=[], win_rate_percent=None)
                if qid == "Q3":
                    item["win_rate_percent"] = row["win_rate_percent_text"]
                    if row["closed_trades"] < config["minimum_closes"]:
                        item["risk_codes"].append("SMALL_SAMPLE")
            items.append(item)
        data = {"kind": "wallet_watchlist" if qid == "Q12" else "wallet_rank", "items": items}
    elif qid in {"Q4", "Q5"}:
        base = sql_text("metrics4_ctes.sql")
        target = await select(conn, base + " SELECT * FROM target", params)
        if not target:
            raise ValueError(f"{qid}: target lacks an eligible, nonzero four-metric vector for {window} days")
        rows = await select(conn, base + " SELECT *,row_number() OVER(ORDER BY distance,wallet_address) AS rank,"
                            "(1-distance)::numeric::text AS similarity,distance::numeric::text AS cosine_distance "
                            "FROM candidates ORDER BY distance,wallet_address LIMIT %(limit)s", params)
        data = {"kind": "similar_wallets", "target": metrics(target[0]), "items": [
            {**metrics(row), "rank": row["rank"], "similarity": row["similarity"], "cosine_distance": row["cosine_distance"]} for row in rows]}
        constraints = {"target_excluded": True, "basis": "pnl_roi_win_rate_trade_count", "ordering": "cosine_distance_then_address", "max_candidates": limit}
    elif qid == "Q6":
        pool = await select(conn, sql_text("dataset_diversity.sql"), {"batch_id": batch, "feature_version": source["feature_version"]})
        available = [r for r in pool if r["available"]]
        items = []
        selected = await reference_representatives(conn, pool, params)
        for rank, row in enumerate(selected, 1):
            item = {**metrics(row), "rank": rank, "pnl_rank": row["pnl_rank"], "selection_score": row["selection_score"],
                    "roi_percent": row["roi_percent"], "win_rate_percent": row["win_rate_percent"],
                    "style_description": "交易表现说明待人工审核", "features": []}
            for name, value, unit in [("pnl_sol", row["pnl_sol"], "SOL"), ("roi", row["roi_text"], "ratio"),
                                      ("win_rate", row["win_rate_text"], "ratio"), ("trade_count", str(row["trade_count"]), "count")]:
                item["features"].append({"name": name, "value": value, "unit": unit, "source": "database", "evidence_id": row["evidence_id"]})
            items.append(item)
        data = {"kind": "diverse_wallets", "items": items}
        constraints = {"max_representatives": limit, "original_top20": [metrics(r) for r in pool],
                       "available_wallets": [r["wallet_address"] for r in available],
                       "reference_selection": "mmr_greedy_unique_ordered_gold_v2",
                       "comparison": "ordered independent greedy MMR gold: 0.5 profit relevance + 0.5 minimum normalized distance, threshold 0.15; ties by pnl_rank/address"}
    elif qid in {"Q8", "Q9", "Q10"}:
        data, constraints = await reference_comparison(conn, scenario, params)
    elif qid == "Q11":
        rows = await select(conn, sql_text("dataset_metrics.sql"), params)
        if not rows:
            raise ValueError("Q11: target has no unblocked 180-day metric record")
        data = {"kind": "wallet_profile", "items": [metrics(rows[0])]}
    elif qid == "Q7":
        data = definition_data(message)
    if qid == "Q13":
        status, code = "unknown", "UNKNOWN_INTENT"
    elif not data["items"]:
        status, code = "no_data", "NO_DATA"
    meta = Meta(returned_count=len(data["items"]) if data else 0, requested_count=limit)
    if window is not None:
        meta = Meta(**{**meta.model_dump(), "batch_id": batch, "as_of": source["as_of"], "window_days": window,
                       "metric_version": source["metric_version"], "feature_version": source["feature_version"],
                       "data_source": source["source"], "is_mock": source["source"] == "mock_dune"})
    if qid == "Q7":
        meta.data_source = GLOSSARY_SOURCE
    if qid == "Q9":
        meta.per_metric_limit = 3
    if qid == "Q11":
        meta.answer_policy = "profile-four-metrics-three-sentences-v1"
    if qid == "Q12":
        meta.answer_policy = "filtered-watchlist-four-metrics-v1"
    answer = envelope(status=status, code=code, intent=intent, scenario=None if qid == "Q13" else scenario,
                      message=UNKNOWN if qid == "Q13" else "文字内容待人工审核。", data=data, meta=meta.model_dump())
    locale = config.get("question_locale", "zh")
    return ChatResponse.model_validate(localized(answer, locale)).model_dump(mode="json"), constraints


async def generate(conn, dataset_version, *, batch_id=None, short=SHORT, long=LONG, minimum_closes=20, locale=None):
    if not dataset_version.strip() or len(dataset_version) > 100:
        raise ValueError("dataset_version must contain 1..100 characters")
    config = {"short_wallet": validate_address(short), "long_wallet": validate_address(long), "minimum_closes": minimum_closes}
    locale = configured_locale(locale)
    # Historical Chinese datasets had no locale key. Keep their frozen records byte-compatible.
    if locale != "zh":
        config["question_locale"] = locale
    if type(minimum_closes) is not int or not 1 <= minimum_closes <= 1000:
        raise ValueError("minimum_closes must be an integer in 1..1000")
    snap = await snapshot(conn, batch_id)
    source = {"batch_id": snap["batch_text"], "as_of": snap["as_of"].isoformat(), "source": snap["source"],
              "metric_version": snap["metric_version"], "feature_version": snap["feature_version"],
              "source_hash": snap["source_hash"], "fingerprint": await fingerprint(conn, snap["batch_text"]),
              "oracle_version": ORACLE_VERSION, "oracle_hash": oracle_hash()}
    rows = []
    oracle_names = {"Q1": "top", "Q2": "top", "Q3": "win_rate", "Q4": "similar", "Q5": "similar", "Q6": "diverse", "Q11": "evaluate", "Q12": "filtered_watchlist"}
    for spec in definitions(short, long, locale=locale):
        qid, scenario, _, window, limit, message = spec
        answer, constraints = await reference(conn, spec, source, config)
        expected = Expected(scenario=None if qid == "Q13" else scenario, code=answer["code"], window_days=window,
                            target_window=window, limit=max(1, limit), sql_oracle=oracle_names.get(qid, "none"),
                            wallet_address=short if qid in {"Q4", "Q8", "Q9"} else long if qid in {"Q5", "Q11"} else None,
                            exact={"data.kind": answer["data"]["kind"]} if answer["data"] else {})
        value = Case(case_id=qid, scenario=scenario, turns=[Turn(question_id=qid, message=message, expected=expected)]).model_dump(mode="json")
        row_id = uuid5(NAMESPACE_URL, dataset_version + ":" + qid + ":" + digest(value))
        rubric = ["文字必须忠于已有四指标，缺失数据明确说明，不推断未来收益"]
        if qid == "Q7":
            rubric = ["人工确认PnL、ROI、胜率、交易次数四项定义及项目口径准确完整"]
        elif qid == "Q13":
            rubric = ["人工确认输入超出业务范围，正确返回兜底且没有钱包数据", "提示语使用当前Q13能力范围说明"]
        truth = {"format": FORMAT, "source": source, "builder_config": config,
                 "judgement": "manual" if qid in MANUAL_IDS else "sql_structured",
                 "expected_response": answer, "constraints": constraints,
                 "comparison": {"always_check": ["status", "code", "scenario", "data.kind", "meta.batch_id", "meta.window_days"],
                                "numeric_fields": ["pnl_sol", "roi", "win_rate", "trade_count"],
                                "ignore": ["request_id", "session_id", "meta.trace_id", "message", "analysis", "data.items[].style_description", "data.items[].selection_score"],
                                "item_policy": "ordered_reference",
                                "human_required": qid in MANUAL_IDS},
                 "manual_review": {"status": "pending", "primary": qid in MANUAL_IDS, "rubric": rubric}}
        rows.append({"case_version_id": str(row_id), "dataset_version": dataset_version, "case_id": qid,
                     "scenario": scenario, "test_case": value, "ground_truth": truth})
    return rows


def manifest(rows):
    manual_ids = [r["case_id"] for r in rows if r["ground_truth"].get("judgement") == "manual"]
    return {"format": rows[0]["ground_truth"].get("format", FORMAT) if rows else FORMAT, "dataset_version": rows[0]["dataset_version"] if rows else None,
            "case_count": len(rows), "batch_id": rows[0]["ground_truth"]["source"]["batch_id"] if rows else None,
            "dataset_hash": digest(rows), "manual_case_ids": manual_ids, "human_review_complete": False, "cases": rows}


async def connect(dsn):
    return await psycopg.AsyncConnection.connect(dsn, autocommit=True, row_factory=dict_row, connect_timeout=5,
                                                options="-c timezone=UTC -c statement_timeout=15000 -c search_path=pg_catalog,smart_money,public")


async def preview(dsn, dataset_version, **kwargs):
    async with await connect(dsn) as conn:
        async with conn.transaction():
            await conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            return manifest(await generate(conn, dataset_version, **kwargs))


async def build(dsn, dataset_version, *, expected_hash=None, **kwargs):
    async with await connect(dsn) as conn:
        await conn.execute("SELECT pg_advisory_lock(hashtextextended(%s,0))", ("smart_money:dataset:" + dataset_version,))
        try:
            async with conn.transaction():
                await conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                rows = await generate(conn, dataset_version, **kwargs)
                if expected_hash is not None and digest(rows) != expected_hash:
                    raise ValueError("Preview differs from the current source or configuration; create and review a new preview")
                old = await select(conn, "SELECT case_version_id::text,dataset_version,case_id,scenario,test_case,ground_truth "
                                   "FROM smart_money.eval_dataset WHERE dataset_version=%s ORDER BY substring(case_id FROM '[0-9]+')::int", (dataset_version,))
                if old:
                    if old != rows:
                        raise ValueError("dataset version is frozen or incomplete; use a new dataset_version, never overwrite")
                    result = manifest(rows)
                    result["operation"] = "unchanged"
                    return result
                for row in rows:
                    await conn.execute(
                        "INSERT INTO smart_money.eval_dataset(case_version_id,dataset_version,case_id,scenario,test_case,ground_truth) VALUES(%s,%s,%s,%s,%s,%s)",
                        (row["case_version_id"], dataset_version, row["case_id"], row["scenario"], Jsonb(row["test_case"]), Jsonb(row["ground_truth"])),
                    )
                result = manifest(rows)
                result["operation"] = "inserted"
                return result
        finally:
            await conn.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))", ("smart_money:dataset:" + dataset_version,))


def differences(actual, expected, path="", limit=20):
    result = []
    if isinstance(expected, dict) and isinstance(actual, dict):
        for key in sorted(set(expected) | set(actual)):
            name = (path + "." if path else "") + key
            if key not in expected or key not in actual:
                result.append(name + ":missing_or_extra")
            else:
                result.extend(differences(actual[key], expected[key], name, limit))
            if len(result) >= limit:
                break
    elif isinstance(expected, list) and isinstance(actual, list):
        if len(actual) != len(expected):
            result.append(path + ":length")
        for index, (a, e) in enumerate(zip(actual, expected)):
            result.extend(differences(a, e, f"{path}[{index}]", limit))
            if len(result) >= limit:
                break
    elif type(actual) is not type(expected) or actual != expected:
        result.append(path + ":value")
    return result[:limit]


def numeric_equal(actual, expected):
    if actual is None or expected is None:
        return actual is expected
    try:
        return Decimal(str(actual)).is_finite() and Decimal(str(actual)) == Decimal(str(expected))
    except (ValueError, InvalidOperation):
        return False


async def validate(dsn, dataset_version, *, require_active=True, require_fresh=False, max_age_hours=24):
    checks, warnings = [], []

    def check(name, passed, detail=None):
        checks.append({"name": name, "passed": bool(passed), **({"detail": detail} if detail else {})})

    async with await connect(dsn) as conn:
        async with conn.transaction():
            await conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            rows = await select(conn, "SELECT case_version_id::text,dataset_version,case_id,scenario,test_case,ground_truth "
                                "FROM smart_money.eval_dataset WHERE dataset_version=%s ORDER BY case_id", (dataset_version,))
            by_id = {r["case_id"]: r for r in rows}
            check("thirteen_unique_questions", set(by_id) == {f"Q{i}" for i in range(1, 14)} and len(rows) == 13)
            if rows:
                try:
                    first = by_id.get("Q1", rows[0])["ground_truth"]
                    source, config = first["source"], first["builder_config"]
                    check("reference_format", first["format"] == FORMAT)
                    check("same_frozen_source", all(r["ground_truth"].get("source") == source for r in rows))
                    snap = await snapshot(conn, source["batch_id"])
                    active = await snapshot(conn) if require_active else snap
                    check("active_snapshot", snap["batch_text"] == active["batch_text"])
                    ages = await select(conn, "SELECT extract(epoch FROM now()-%s::timestamptz)/3600 AS age", (snap["as_of"],))
                    age = ages[0]["age"]
                    check("snapshot_not_future", age is not None and age >= 0)
                    fresh = age is not None and 0 <= age <= max_age_hours
                    check("snapshot_freshness", fresh or not require_fresh)
                    if age is not None and age > max_age_hours:
                        warnings.append(
                            "Snapshot exceeds freshness threshold; "
                            + ("API may reject DATA_STALE. Do not treat this as a model failure."
                               if require_fresh else "expiry checking was not required for this validation.")
                        )
                    check("unchanged_market_facts", await fingerprint(conn, source["batch_id"]) == source["fingerprint"])
                    regenerated = await generate(conn, dataset_version, batch_id=source["batch_id"],
                                                 short=config["short_wallet"], long=config["long_wallet"], minimum_closes=config["minimum_closes"],
                                                 locale=config.get("question_locale", "zh"))
                    for expected in regenerated:
                        qid = expected["case_id"]
                        if qid not in by_id:
                            continue
                        row = by_id[qid]
                        try:
                            Case.model_validate(row["test_case"])
                            ChatResponse.model_validate(row["ground_truth"]["expected_response"])
                            check(qid + ":schema", True)
                        except (ValueError, KeyError, TypeError):
                            check(qid + ":schema", False)
                        diff = differences(row, expected)
                        check(qid + ":frozen_reference", not diff, diff)
                        if qid not in MANUAL_IDS:
                            answer = row["ground_truth"]["expected_response"]
                            window = answer["meta"]["window_days"]
                            items = list(answer["data"]["items"])
                            if answer["data"].get("target"):
                                items.append(answer["data"]["target"])
                            if qid == "Q6":
                                items += row["ground_truth"]["constraints"].get("original_top20", [])
                            for index, item in enumerate(items):
                                # Direct metric read is independent of reference ranking and rendering.
                                raw = await select(conn, "SELECT realized_pnl_sol::text AS pnl_sol,roi::text AS roi,win_rate::text AS win_rate,trade_count "
                                                   "FROM smart_money.wallet_metrics WHERE batch_id=%s AND wallet_address=%s AND window_days=%s",
                                                   (source["batch_id"], item["wallet_address"], window))
                                ok = bool(raw) and all(k in item and numeric_equal(item[k], v) for k, v in raw[0].items())
                                check(f"{qid}:raw_metrics:{index}", ok)
                            if qid in {"Q1", "Q2", "Q3", "Q12"}:
                                # A second ordering oracle does not load dataset_rank.sql.
                                predicate = "eligible AND NOT is_blocked"
                                ordering = "realized_pnl_sol DESC,wallet_address"
                                if qid == "Q3":
                                    predicate += " AND win_rate IS NOT NULL AND closed_trades>0"
                                    ordering = "win_rate DESC,closed_trades DESC,wallet_address"
                                if qid == "Q12":
                                    predicate += " AND realized_pnl_sol>0 AND win_rate>0.70 AND trade_count>=2"
                                limit = 10 if qid == "Q12" else 3 if qid == "Q3" else 8
                                ranked = await select(conn, "SELECT wallet_address::text AS address FROM smart_money.wallet_metrics "
                                    "WHERE batch_id=%s AND window_days=%s AND " + predicate + " ORDER BY " + ordering + " LIMIT %s",
                                    (source["batch_id"], window, limit))
                                observed = answer["data"]["items"]
                                check(qid + ":independent_rank", [i["wallet_address"] for i in observed] == [r["address"] for r in ranked]
                                      and [i["rank"] for i in observed] == list(range(1, len(observed)+1)))
                            elif qid in {"Q4", "Q5"}:
                                wallet = config["short_wallet"] if qid == "Q4" else config["long_wallet"]
                                limit = 2 if qid == "Q4" else 5
                                ranked = await select(conn, sql_text("metrics4_ctes.sql") +
                                    " SELECT wallet_address FROM (SELECT wallet_address,row_number() OVER(ORDER BY distance,wallet_address) AS position "
                                    "FROM candidates) ordered WHERE position<=%(limit)s ORDER BY position",
                                    {"batch_id": source["batch_id"], "window_days": window, "wallet_address": wallet, "limit": limit})
                                observed = answer["data"]["items"]
                                check(qid + ":independent_nearest", [i["wallet_address"] for i in observed] == [r["wallet_address"] for r in ranked]
                                      and answer["data"]["target"]["wallet_address"] == wallet and wallet not in {i["wallet_address"] for i in observed})
                            elif qid == "Q6":
                                pool = await select(conn, "SELECT wallet_address::text AS address FROM smart_money.wallet_metrics "
                                    "WHERE batch_id=%s AND window_days=30 AND eligible AND NOT is_blocked "
                                    "ORDER BY realized_pnl_sol DESC,wallet_address LIMIT 20", (source["batch_id"],))
                                expected_ids = [r["address"] for r in pool]
                                actual_ids = [i["wallet_address"] for i in row["ground_truth"]["constraints"]["original_top20"]]
                                selected_ids = [i["wallet_address"] for i in answer["data"]["items"]]
                                check("Q6:independent_original_pool", actual_ids == expected_ids
                                      and len(selected_ids) <= 5 and len(set(selected_ids)) == len(selected_ids)
                                      and set(selected_ids) <= set(expected_ids))
                            elif qid == "Q11":
                                check("Q11:independent_target", window == 180 and all(i["wallet_address"] == config["long_wallet"] for i in items))
                except (ValueError, KeyError, TypeError, IndexError) as exc:
                    check("reference_integrity", False, type(exc).__name__ + ": " + str(exc))
    valid = bool(rows) and all(c["passed"] for c in checks)
    return {"dataset_version": dataset_version, "automatic_valid": valid, "case_count": len(rows),
            "manual_case_ids": MANUAL_IDS, "text_review_pending": [f"Q{i}" for i in range(1, 14)],
            "human_review_complete": False, "checks": checks, "warnings": warnings}


async def export(dsn, dataset_version):
    async with await connect(dsn) as conn:
        rows = await select(conn, "SELECT case_version_id::text,dataset_version,case_id,scenario,test_case,ground_truth "
                            "FROM smart_money.eval_dataset WHERE dataset_version=%s ORDER BY substring(case_id FROM '[0-9]+')::int", (dataset_version,))
        if not rows:
            raise ValueError("dataset version not found")
        return manifest(rows)


def resolve_dsn(env_file):
    values = dotenv_values(env_file) if Path(env_file).exists() else {}
    dsn = os.environ.get("EVAL_DATABASE_DSN") or values.get("EVAL_DATABASE_DSN") or values.get("AGENT_SESSION_DSN")
    if not dsn:
        raise ValueError("Set EVAL_DATABASE_DSN or provide an env file containing AGENT_SESSION_DSN")
    return dsn


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["preview", "build", "validate", "export"])
    parser.add_argument("--env-file", type=Path, default=Path("smart_money_agent/.env"))
    parser.add_argument("--dataset-version", required=True)
    parser.add_argument("--batch-id", help="published UUID; omitted resolves current active snapshot")
    parser.add_argument("--short-wallet", default=SHORT)
    parser.add_argument("--long-wallet", default=LONG)
    parser.add_argument("--minimum-closes", type=int, default=20)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--preview-file", type=Path, help="build exactly the reviewed preview; fail if data/config changed")
    parser.add_argument("--allow-inactive", action="store_true", help="validate a historical pinned dataset")
    parser.add_argument("--require-fresh", action="store_true")
    parser.add_argument("--max-age-hours", type=int, default=24)
    args = parser.parse_args()
    if not 1 <= args.max_age_hours <= 72:
        parser.error("max-age-hours must be in 1..72")

    async def run():
        dsn = resolve_dsn(args.env_file)
        if args.action in {"preview", "build"}:
            kwargs = {"locale": configured_locale(env_file=args.env_file), "batch_id": args.batch_id, "short": args.short_wallet, "long": args.long_wallet, "minimum_closes": args.minimum_closes}
            if args.preview_file:
                if args.action != "build":
                    raise ValueError("preview-file is only supported by build")
                reviewed = json.loads(args.preview_file.read_text())
                if reviewed.get("dataset_version") != args.dataset_version or reviewed.get("format") != FORMAT:
                    raise ValueError("preview version/format does not match")
                if reviewed.get("dataset_hash") != digest(reviewed.get("cases")) or len(reviewed.get("cases", [])) != 13:
                    raise ValueError("preview manifest is incomplete or modified")
                truth = reviewed["cases"][0]["ground_truth"]
                cfg = truth["builder_config"]
                if args.batch_id and args.batch_id != truth["source"]["batch_id"]:
                    raise ValueError("explicit batch does not match preview")
                kwargs.update(locale=cfg.get("question_locale", "zh"), batch_id=truth["source"]["batch_id"], short=cfg["short_wallet"], long=cfg["long_wallet"], minimum_closes=cfg["minimum_closes"], expected_hash=reviewed["dataset_hash"])
            result = await (preview if args.action == "preview" else build)(dsn, args.dataset_version, **kwargs)
        elif args.action == "validate":
            result = await validate(dsn, args.dataset_version, require_active=not args.allow_inactive,
                                    require_fresh=args.require_fresh, max_age_hours=args.max_age_hours)
        else:
            result = await export(dsn, args.dataset_version)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
        summary = {k: v for k, v in result.items() if k not in {"cases", "checks"}}
        if "checks" in result:
            summary["failed_checks"] = [c for c in result["checks"] if not c["passed"]]
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 1 if result.get("automatic_valid") is False else 0

    try:
        code = asyncio.run(run())
    except psycopg.Error as exc:
        print(json.dumps({"error": type(exc).__name__, "message": "Database operation failed; verify connectivity and evaluation permissions. Credentials are never printed."}))
        code = 2
    except (ValueError, OSError) as exc:
        print(json.dumps({"error": type(exc).__name__, "message": str(exc)}, ensure_ascii=False))
        code = 2
    raise SystemExit(code)


if __name__ == "__main__":
    main()
