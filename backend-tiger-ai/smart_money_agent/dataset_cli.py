"""Offline SQL-backed ten-question dataset builder; never calls Chatbot, LLM or ETL.

Only eval_dataset is written. Business facts, conversations and old dataset
versions are never updated. Human reference text is explicitly not approved.
"""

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

FORMAT = "ten-question-sql-dataset-v1"
ORACLE_VERSION = "ten-question-reference-v1"
SHORT = "rbY9uPFtANocAM59coSXdFoX1yeHD6Bw9XKX9RvDsUR"
LONG = "GFWRfi3WTVZmWPpPF9h5tYmSz9QUUb3gVEiEUjG2mFFf"
MANUAL_IDS = ["Q7", "Q10"]


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def sql_text(name):
    return files("smart_money_agent").joinpath("sql/" + name).read_text()


def oracle_hash():
    names = ["dataset_rank.sql", "dataset_metrics.sql", "dataset_diversity.sql", "metrics4_ctes.sql"]
    return digest({**{name: sql_text(name) for name in names}, "version": ORACLE_VERSION})


def definitions(short=SHORT, long=LONG):
    validate_address(short)
    validate_address(long)
    return [
        ("Q1", "top_wallets", "rank_query", 30, 3, "最近30天Solana已实现盈亏TOP3的钱包地址？"),
        ("Q2", "top_wallets", "rank_query", 180, 3, "最近180天Solana已实现盈亏TOP3的钱包地址？"),
        ("Q3", "top_win_rate", "rank_query", 30, 3, "最近30天Solana胜率TOP3的钱包地址？"),
        ("Q4", "similar_short", "similar_wallet", 30, 3, f"帮我找最多3个与钱包 {short} 最近30天交易表现最接近的钱包，并用一句话总结它们的共同表现；"),
        ("Q5", "similar_long", "similar_wallet", 180, 2, f"找最多2个与钱包 {long}最近180天交易表现最接近的钱包，用一句话总结返回钱包体现交易表现的共同特点；"),
        ("Q6", "diverse_wallets", "similar_wallet", 30, 3, "查询最近30天Solana已实现盈亏前20钱包，从中选出3个交易表现差异化的钱包，请用两句话概括它们的差异，然后展示各自的指标；"),
        ("Q7", "metric_definitions", "metric_explain", None, 4, "请解释 PnL、胜率、ROI、交易次数这四个交易指标分别是什么意思？"),
        ("Q8", "wallet_profile", "wallet_evaluate", 180, 1, f"根据已经查询到的数据，请用3句话概括钱包 {long}最近180天的收益、交易次数和数据解读时需要注意的地方。"),
        ("Q9", "filtered_watchlist", "rank_query", 30, 10, "筛选最近30天已实现盈亏大于0、胜率高于70%、交易次数不少于2次的钱包，按盈亏从高到低，给我最多10个的观察清单。"),
        ("Q10", "unknown", "unknown", None, 0, "今天上海天气怎么样？"),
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
      (SELECT md5(coalesce(string_agg(row_to_json(m)::text,E'\n' ORDER BY wallet_address,window_days),''))
       FROM smart_money.wallet_metrics m WHERE batch_id=%(batch)s) AS metrics,
      (SELECT md5(coalesce(string_agg(row_to_json(v)::text,E'\n' ORDER BY wallet_address,window_days),''))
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
              "ranking": "profit", "wallet_address": config["short_wallet"] if qid == "Q4" else config["long_wallet"]}
    data, constraints = None, {}
    status, code = "ok", "OK"
    if qid in {"Q1", "Q2", "Q3", "Q9"}:
        params["ranking"] = "win_rate" if qid == "Q3" else "watchlist" if qid == "Q9" else "profit"
        rows = await select(conn, sql_text("dataset_rank.sql"), params)
        items = []
        for row in rows:
            item = {**metrics(row), "rank": row["rank"], "risk_codes": ["HISTORICAL_NOT_PREDICTIVE"]}
            if qid == "Q9":
                item["reasons"] = ["CURRENT_SNAPSHOT", "PNL_POSITIVE", "WIN_RATE_GT_70_PERCENT", "TRADE_COUNT_GTE_2"]
            else:
                item.update(closed_trades=row["closed_trades"], token_count=row["token_count"], data_coverage=row["coverage_text"], reasons=[], win_rate_percent=None)
                if qid == "Q3":
                    item["win_rate_percent"] = row["win_rate_percent_text"]
                    if row["closed_trades"] < config["minimum_closes"]:
                        item["risk_codes"].append("SMALL_SAMPLE")
            items.append(item)
        data = {"kind": "wallet_watchlist" if qid == "Q9" else "wallet_rank", "items": items}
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
        for rank, row in enumerate(available[:limit], 1):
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
                       "reference_selection": "profit_order_example_not_unique_gold",
                       "comparison": "check membership/count/four metrics against pool; manually review diversity; optimized identities need not equal this example"}
    elif qid == "Q8":
        rows = await select(conn, sql_text("dataset_metrics.sql"), params)
        if not rows:
            raise ValueError("Q8: target has no unblocked 180-day metric record")
        data = {"kind": "wallet_profile", "items": [metrics(rows[0])]}
    elif qid == "Q7":
        data = definition_data(message)
    if qid == "Q10":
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
    if qid == "Q8":
        meta.answer_policy = "profile-four-metrics-three-sentences-v1"
    if qid == "Q9":
        meta.answer_policy = "filtered-watchlist-four-metrics-v1"
    answer = envelope(status=status, code=code, intent=intent, scenario=None if qid == "Q10" else scenario,
                      message=UNKNOWN if qid == "Q10" else "文字内容待人工审核。", data=data, meta=meta.model_dump())
    return ChatResponse.model_validate(answer).model_dump(mode="json"), constraints


async def generate(conn, dataset_version, *, batch_id=None, short=SHORT, long=LONG, minimum_closes=20):
    if not dataset_version.strip() or len(dataset_version) > 100:
        raise ValueError("dataset_version must contain 1..100 characters")
    config = {"short_wallet": validate_address(short), "long_wallet": validate_address(long), "minimum_closes": minimum_closes}
    if type(minimum_closes) is not int or not 1 <= minimum_closes <= 1000:
        raise ValueError("minimum_closes must be an integer in 1..1000")
    snap = await snapshot(conn, batch_id)
    source = {"batch_id": snap["batch_text"], "as_of": snap["as_of"].isoformat(), "source": snap["source"],
              "metric_version": snap["metric_version"], "feature_version": snap["feature_version"],
              "source_hash": snap["source_hash"], "fingerprint": await fingerprint(conn, snap["batch_text"]),
              "oracle_version": ORACLE_VERSION, "oracle_hash": oracle_hash()}
    rows = []
    oracle_names = {"Q1": "top", "Q2": "top", "Q3": "win_rate", "Q4": "similar", "Q5": "similar", "Q6": "diverse", "Q8": "evaluate", "Q9": "filtered_watchlist"}
    for spec in definitions(short, long):
        qid, scenario, _, window, limit, message = spec
        answer, constraints = await reference(conn, spec, source, config)
        expected = Expected(scenario=None if qid == "Q10" else scenario, code=answer["code"], window_days=window,
                            target_window=window, limit=max(1, limit), sql_oracle=oracle_names.get(qid, "none"),
                            wallet_address=short if qid == "Q4" else long if qid in {"Q5", "Q8"} else None,
                            exact={"data.kind": answer["data"]["kind"]} if answer["data"] else {})
        value = Case(case_id=qid, scenario=scenario, turns=[Turn(question_id=qid, message=message, expected=expected)]).model_dump(mode="json")
        row_id = uuid5(NAMESPACE_URL, dataset_version + ":" + qid + ":" + digest(value))
        rubric = ["文字必须忠于已有四指标，缺失数据明确说明，不推断未来收益"]
        if qid == "Q7":
            rubric = ["人工确认PnL、ROI、胜率、交易次数四项定义及项目口径准确完整"]
        elif qid == "Q10":
            rubric = ["人工确认输入超出业务范围，正确返回兜底且没有钱包数据", "提示语使用当前已实现短版；用户旧长版需人工确认，建集不修改业务话术"]
        truth = {"format": FORMAT, "source": source, "builder_config": config,
                 "judgement": "manual" if qid in MANUAL_IDS else "sql_structured",
                 "expected_response": answer, "constraints": constraints,
                 "manual_review": {"status": "pending", "primary": qid in MANUAL_IDS, "rubric": rubric}}
        rows.append({"case_version_id": str(row_id), "dataset_version": dataset_version, "case_id": qid,
                     "scenario": scenario, "test_case": value, "ground_truth": truth})
    return rows
                            wallet_address=short if qid == "Q4" else long if qid in {"Q5", "Q8"} else None,
                            exact={"data.kind": answer["data"]["kind"]} if answer["data"] else {})
        case = Case(case_id=qid, scenario=scenario, turns=[Turn(question_id=qid, message=message, expected=expected)])
        value = case.model_dump(mode="json")
        row_id = uuid5(NAMESPACE_URL, dataset_version + ":" + qid + ":" + digest(value))
        truth = {"format": FORMAT, "source": source, "builder_config": config,
                 "judgement": "manual" if qid in MANUAL_IDS else "sql_structured",
                 "expected_response": answer, "constraints": constraints,
                 "manual_review": {"status": "pending", "primary": qid in MANUAL_IDS,
                                   "rubric": ["文字忠于已有四指标，缺失明确说明，不推断未来收益", "按问题要求控制一句/两句/三句话；Q7核对四项定义，Q10核对能力提示"]},
                 "comparison": {"ignore": ["request_id", "session_id", "meta.trace_id", "message", "analysis"],
                                "numeric_fields": ["pnl_sol", "roi", "win_rate", "trade_count"],
                                "q6_reference_not_unique": qid == "Q6"}}
        rows.append({"case_version_id": str(row_id), "dataset_version": dataset_version, "case_id": qid,
                     "scenario": scenario, "test_case": value, "ground_truth": truth})
    return rows
