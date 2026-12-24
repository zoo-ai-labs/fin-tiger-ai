"""Reproducible synthetic aggregate facts, never real chain observations.

Generation uses latent scenario families, not the online RRF/reranking score.
Financial arithmetic here constructs test fixtures only; runtime calculations
remain in the existing controlled SQL. Gold stays outside the ingestion payload.
"""

from collections import Counter
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
from pathlib import Path
import random

from data_etl.models import WalletAggregate

VERSION = "wallets-1000-v2"
SEED = 20261113
UPDATED = "2026-11-13T00:00:00Z"
SHORT = "FLiNTXPwppyoJabCoxc2uiiRygAHpmMXajiDXo2Ub1z"
STEADY = "E2uCGJ4TtYyKPGaK57UMfbs9sgaumwDEZF1aAY6fF3mS"
GROUPS = {
    "legacy": 27,
    "anchors": 4,
    "short_style": 220,
    "steady_style": 220,
    "hard_neighbors": 250,
    "background": 200,
    "boundaries": 79,
}
QUANTUM = Decimal("0.000000000001")


def number(value):
    return format(Decimal(str(value)).quantize(QUANTUM, rounding=ROUND_HALF_UP), "f")


def address(seed, group, index):
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    raw = hashlib.sha256(f"{VERSION}:{seed}:{group}:{index}".encode()).digest()
    value = int.from_bytes(raw, "big")
    text = ""
    while value:
        value, digit = divmod(value, 58)
        text = alphabet[digit] + text
    return "1" * (len(raw) - len(raw.lstrip(b"\0"))) + text


def label(confidence):
    return {
        "confidence": number(confidence),
        "evidence": ["synthetic fixture; not chain evidence"],
        "label_version": "synthetic-label-v2",
        "source_updated_at": UPDATED,
    }


def base_profile(**changes):
    return {
        "frequency": 12,
        "active": Decimal(".8"),
        "holding": 900,
        "capital": 1200,
        "roi": Decimal(".35"),
        "win": Decimal(".58"),
        "tokens": 34,
        "median_buy": 3,
        "top_weight": Decimal(".28"),
        "volatility": Decimal(".01"),
        "drawdown": Decimal(".1"),
        "sell_buy": Decimal(".95"),
        "interval": Decimal(".55"),
        "entropy": Decimal("2.4"),
        "same_slot": Decimal(".03"),
        **changes,
    }


def aggregate(wallet, window, p, style, previous=None):
    trades = max(1, int(Decimal(str(p["frequency"])) * window))
    active = max(1, min(window, trades, int(Decimal(str(p["active"])) * window)))
    capital = Decimal(str(p["capital"]))
    pnl = capital * Decimal(str(p["roi"]))
    closes = max(1, int(trades * 0.75))
    wins = int(closes * Decimal(str(p["win"])))
    losses = closes - wins
    tokens = min(trades, int(p["tokens"]))
    if previous:
        trades = max(trades, previous["trade_count"])
        active = max(active, previous["active_days"])
        tokens = max(tokens, previous["token_count"])
        closes = max(closes, previous["winning_closes"] + previous["losing_closes"])
        extra = closes - previous["winning_closes"] - previous["losing_closes"]
        wins = previous["winning_closes"] + int(extra * Decimal(str(p["win"])))
        losses = closes - wins
        capital = max(capital, Decimal(previous["invested_capital_sol"]))
    row = {
        "wallet_address": wallet,
        "window_days": window,
        "realized_pnl_sol": number(pnl),
        "invested_capital_sol": number(capital),
        "winning_closes": wins,
        "losing_closes": losses,
        "breakeven_closes": 0,
        "trade_count": trades,
        "token_count": tokens,
        "active_days": active,
        "data_coverage": number(1),
        "eligible": True,
        "labels": {style: label(".94")} if style in {"short_term", "steady"} else {"ordinary": label(".9")},
        "features": {},
        "exclusion_reasons": [],
    }
    set_features(row, p)
    return row


def set_features(row, p):
    capital = Decimal(row["invested_capital_sol"])
    closes = row["winning_closes"] + row["losing_closes"]
    if not capital or not closes:
        row["features"] = {"vector_inputs": None, "missing_reasons": ["undefined_roi_or_win_rate"]}
        return
    values = [
        Decimal(row["trade_count"]) / row["window_days"],
        Decimal(row["active_days"]) / row["window_days"],
        p["holding"],
        Decimal(str(p["holding"])) * 3,
        p["median_buy"],
        Decimal(str(p["median_buy"])) * 3,
        row["token_count"],
        p["top_weight"],
        Decimal(row["winning_closes"]) / closes,
        Decimal(row["realized_pnl_sol"]) / capital,
        capital * Decimal(str(p["volatility"])),
        p["drawdown"],
        p["sell_buy"],
        p["interval"],
        p["entropy"],
        p["same_slot"],
    ]
    row["features"] = {"vector_inputs": [number(v) for v in values], "missing_reasons": []}


def pair(wallet, p30, p180, style):
    short = aggregate(wallet, 30, p30, style)
    return [short, aggregate(wallet, 180, p180, style, short)]


def build_dataset(legacy, seed=SEED):
    rng = random.Random(seed)

    def uniform(a, b):
        return Decimal(str(rng.uniform(a, b)))

    rows = deepcopy(legacy)
    assert len(rows) == 27
    memberships = []

    def add(group, records, family, grade=0):
        rows.extend(records)
        memberships.append(
            {
                "wallet_address": records[0]["wallet_address"],
                "group": group,
                "family": family,
                "relevance_grade": grade,
                "windows": [r["window_days"] for r in records],
            }
        )

    short30 = base_profile()
    short180 = base_profile(
        frequency=Decimal("11.5"),
        capital=7200,
        roi=Decimal(".25"),
        tokens=80,
        holding=1100,
        volatility=Decimal(".0025"),
    )
    anchor = pair(SHORT, short30, short180, "short_term")
    # Match the explicit Q7 example as synthetic, SQL-verifiable facts (34 tokens != trades).
    anchor[0].update(winning_closes=174, losing_closes=126)
    set_features(anchor[0], short30)
    add("anchors", anchor, "short_reference")
    steady180 = base_profile(
        frequency=Decimal("1.6"),
        active=Decimal(".6"),
        holding=350000,
        capital=12000,
        roi=Decimal(".1"),
        win=Decimal(".7"),
        tokens=45,
        median_buy=45,
        volatility=Decimal(".0025"),
        drawdown=Decimal(".06"),
        top_weight=Decimal(".45"),
        interval=Decimal("1.1"),
        entropy=Decimal("1.6"),
        same_slot=Decimal(".005"),
    )
    steady30 = {**steady180, "capital": 2000, "roi": Decimal(".075"), "holding": 250000, "tokens": 12}
    add("anchors", pair(STEADY, steady30, steady180, "steady"), "steady_reference")
    for group, style, count in [("short_style", "short_term", 110), ("steady_style", "steady", 110)]:
        for i in range(count):
            # Broad non-style dimensions vary independently: style relevance is
            # not defined by matching the reference's income or wallet size.
            core = i < 20
            if style == "short_term":
                p = base_profile(
                    frequency=12 * uniform(0.90 if core else 0.78, 1.10 if core else 1.22),
                    active=uniform(0.74 if core else 0.65, 0.86 if core else 0.95),
                    holding=900 * uniform(0.85 if core else 0.70, 1.15 if core else 1.30),
                    capital=uniform(700, 15000),
                    roi=uniform(-0.15, 0.8),
                    win=uniform(0.42, 0.82),
                    tokens=rng.randint(15, 95),
                    median_buy=uniform(0.4, 80),
                    top_weight=uniform(0.08, 0.75),
                    volatility=uniform(0.003, 0.07),
                    drawdown=uniform(0.02, 0.45),
                    sell_buy=uniform(0.3, 2),
                    interval=uniform(0.2, 3),
                    entropy=uniform(1.2, 3),
                    same_slot=uniform(0.001, 0.2),
                )
            else:
                p = {
                    **steady180,
                    "frequency": uniform(0.8, 3.5),
                    "active": uniform(0.4, 0.9),
                    "holding": 350000 * uniform(0.85 if core else 0.7, 1.15 if core else 1.3),
                    "capital": uniform(4000, 30000),
                    "roi": uniform(-0.05, 0.45),
                    "win": uniform(0.5, 0.85),
                    "tokens": rng.randint(12, 90),
                    "median_buy": uniform(5, 180),
                    "top_weight": uniform(0.1, 0.75),
                    "drawdown": Decimal(".06") * uniform(0.85 if core else 0.7, 1.15 if core else 1.3),
                    "volatility": Decimal(".0025") * uniform(0.85 if core else 0.7, 1.15 if core else 1.3),
                    "sell_buy": uniform(0.3, 2),
                    "interval": uniform(0.3, 3),
                    "entropy": uniform(1, 3),
                    "same_slot": uniform(0.001, 0.1),
                }
            if i % 11 == 0:
                p["roi"] = Decimal("-.08")  # Losing candidates must survive Q5 membership checks.
            p180 = {
                **p,
                "capital": Decimal(str(p["capital"])) * 6,
                "tokens": int(p["tokens"]) + rng.randint(0, 80),
            }
            p30 = (
                {**p, "capital": Decimal(str(p["capital"])) / 6, "tokens": max(1, int(p["tokens"]) // 3)}
                if style == "steady"
                else p
            )
            add(group, pair(address(seed, group, i), p30, p180, style), style, 2 if core else 1)
    for i in range(125):
        if i < 64:
            # Both are legitimate intraday strategies, but 2-4 hour, less-active
            # traders differ from the 15-minute active reference.
            p = base_profile(
                frequency=uniform(2, 6),
                holding=uniform(7200, 14400),
                active=uniform(0.2, 0.48),
                capital=uniform(1000, 1500),
                roi=uniform(0.28, 0.42),
                tokens=rng.randint(30, 38),
                median_buy=uniform(2.5, 3.5),
            )
            style = "short_term"
            family = "short_lookalike"
            p30 = p
            p180 = {**p, "capital": Decimal(str(p["capital"])) * 6, "tokens": p["tokens"] + 20}
        else:
            # A stable intraday strategy can have a steady label without matching
            # the reference's multi-day holdings and much lower fluctuation.
            p = {
                **steady180,
                "holding": uniform(30000, 70000),
                "drawdown": uniform(0.11, 0.18),
                "volatility": uniform(0.015, 0.045),
                "capital": uniform(10000, 14000),
                "roi": uniform(0.08, 0.12),
            }
            style = "steady"
            family = "steady_lookalike"
            p30 = {**p, "capital": Decimal(str(p["capital"])) / 6, "tokens": 15}
            p180 = p
        add("hard_neighbors", pair(address(seed, "hard", i), p30, p180, style), family)
    for i in range(100):
        p = base_profile(
            frequency=uniform(0.15, 50),
            active=uniform(0.1, 1),
            holding=uniform(60, 2000000),
            capital=uniform(100, 40000),
            roi=uniform(-0.8, 1.5),
            win=uniform(0.2, 0.9),
            tokens=rng.randint(1, 120),
            median_buy=uniform(0.1, 200),
            top_weight=uniform(0.02, 0.95),
            volatility=uniform(0.001, 0.2),
            drawdown=uniform(0.01, 0.8),
            sell_buy=uniform(0.1, 5),
            interval=uniform(0.1, 5),
            entropy=uniform(0.1, 3.1),
            same_slot=uniform(0, 0.5),
        )
        add(
            "background",
            pair(address(seed, "background", i), p, {**p, "capital": p["capital"] * 6}, "ordinary"),
            "background",
        )
    for i in range(40):
        p = base_profile(frequency=1, capital=1000, roi=Decimal(".1"), tokens=8)
        records = pair(address(seed, "boundary", i), p, {**p, "capital": 6000}, "ordinary")
        kind = [
            "missing_vector",
            "zero_capital",
            "no_closes",
            "low_coverage",
            "blocked",
            "small_sample",
            "watchlist_win_boundary",
            "watchlist_trade_boundary",
        ][i % 8]
        for row in records:
            if kind == "missing_vector":
                row["features"] = {
                    "vector_inputs": None,
                    "missing_reasons": ["synthetic_missing_behavior_features"],
                }
            elif kind == "zero_capital":
                row.update(invested_capital_sol=number(0), realized_pnl_sol=number(0))
                set_features(row, p)
            elif kind == "no_closes":
                row.update(winning_closes=0, losing_closes=0, realized_pnl_sol=number(0))
                set_features(row, p)
            elif kind == "low_coverage":
                row.update(
                    data_coverage=number(".79"), eligible=False, exclusion_reasons=["DATA_COVERAGE_LOW"]
                )
            elif kind == "blocked":
                row["labels"]["blocked"] = label(".99")
                row.update(eligible=False, exclusion_reasons=["BLOCKED"])
            elif kind == "small_sample":
                row.update(
                    trade_count=10,
                    active_days=min(10, row["active_days"]),
                    token_count=3,
                    winning_closes=2,
                    losing_closes=2,
                )
                set_features(row, p)
            elif kind == "watchlist_win_boundary":
                row.update(winning_closes=12, losing_closes=8)
                set_features(row, p)
            else:
                row.update(
                    trade_count=29,
                    active_days=min(29, row["active_days"]),
                    token_count=8,
                    winning_closes=15,
                    losing_closes=5,
                )
                set_features(row, p)
        if i == 39:
            records = records[:1]  # Keep another legitimate missing-180D case; total is exactly 1000.
        add("boundaries", records, kind)
    assert len(rows) == 1000
    for row in rows:
        WalletAggregate.model_validate(row)
    keys = {(r["wallet_address"], r["window_days"]) for r in rows}
    assert len(keys) == 1000
    metadata = {
        "dataset_version": VERSION,
        "seed": seed,
        "synthetic": True,
        "record_count": len(rows),
        "wallet_count": len({r["wallet_address"] for r in rows}),
        "window_counts": dict(Counter(r["window_days"] for r in rows)),
        "group_record_counts": {**GROUPS},
        "legacy_record_count": len(legacy),
        "memberships": memberships,
        "limitations": [
            "Synthetic scenario stress corpus, not real chain evidence",
            "Relevance grades are latent family annotations, not optimized SQL scores",
            "No claim that optimization must win on every target or seed",
        ],
    }
    gold = {
        "dataset_version": VERSION,
        "synthetic": True,
        "annotation_basis": "independent latent trading-style families; core=2, broader similar style=1; other families=0",
        "queries": [
            {
                "question_id": qid,
                "target_wallet": target,
                "window_days": window,
                "relevant_wallets": [
                    {"wallet_address": m["wallet_address"], "grade": m["relevance_grade"]}
                    for m in memberships
                    if m["family"] == family and m["relevance_grade"] > 0
                ],
            }
            for qid, target, window, family in [
                ("Q4", SHORT, 30, "short_term"),
                ("Q6", STEADY, 180, "steady"),
            ]
        ],
        "q5": {
            "source_question": "Q4",
            "window_days": 30,
            "membership": "exactly this mode's actual Q4 response",
            "order": "realized_pnl_sol DESC, wallet_address ASC",
            "fixed_candidate_list": False,
        },
    }
    return rows, metadata, gold


def write_dataset(root: Path, seed=SEED):
    fixture_dir = root / "data_etl/src/data_etl/fixtures"
    legacy_path = fixture_dir / "wallets_legacy_v1.json"
    legacy = json.loads(legacy_path.read_text())
    rows, manifest, gold = build_dataset(legacy, seed)
    body = json.dumps(rows, ensure_ascii=False, indent=2) + "\n"
    gold_body = json.dumps(gold, ensure_ascii=False, indent=2) + "\n"
    manifest["wallets_sha256"] = hashlib.sha256(body.encode()).hexdigest()
    manifest["gold_sha256"] = hashlib.sha256(gold_body.encode()).hexdigest()
    manifest["legacy_file_sha256"] = hashlib.sha256(legacy_path.read_bytes()).hexdigest()
    (fixture_dir / "wallets.json").write_text(body)
    (fixture_dir / "wallets_manifest_v2.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    )
    (root / "evaluation/wallets_gold_v2.json").write_text(gold_body)
    return manifest
