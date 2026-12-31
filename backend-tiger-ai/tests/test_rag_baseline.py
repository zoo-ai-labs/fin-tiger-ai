"""Baseline contracts, grounded generation and Q4 -> Q5 -> Q6 source isolation."""

import json
import os
from pathlib import Path
from uuid import uuid4
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import ValidationError

from smart_money_agent.api import create_app
from smart_money_agent.errors import ModelFailure, PlanRejected
from smart_money_agent.evaluation import Case, Expected, Turn, run_rounds
from smart_money_agent.llm.providers import MockModel
from smart_money_agent.questions import q4, legacy_steady as q6, LEGACY_RERANK as Q5
from smart_money_agent.rag import catalog_for, sentence, validate_summary
from smart_money_agent.security.tool_gate import Scope
from smart_money_agent.settings import Settings
from smart_money_agent.routing import Router
from smart_money_agent.models import ChatRequest


def test_unknown_rag_mode_is_rejected():
    with pytest.raises(ValidationError, match="baseline"):
        Settings(
            _env_file=None,
            reader_dsn="postgresql://reader/db",
            session_dsn="postgresql://session/db",
            rag_mode="unknown",
        )


def evidence():
    scope = Scope("alice", str(uuid4()), str(uuid4()), "similar_wallet", "similar_short", str(uuid4()), 30)
    rows = [
        {
            "batch_id": scope.batch_id,
            "window_days": 30,
            "wallet_address": "wallet-" + str(i),
            "evidence_id": "e" + str(i),
        }
        for i in range(2)
    ]
    claims = [
        {
            "claim_code": "HOLDING_CLOSE",
            "value_text": None,
            "evidence_ids": ["e0", "e1"],
            "batch_id": scope.batch_id,
            "window_days": 30,
            "candidate_count": 2,
        }
    ]
    return scope, rows, claims


@pytest.mark.parametrize("fault", ["foreign_evidence", "window", "batch", "count", "winner", "duplicate"])
def test_group_context_rejects_foreign_or_incomplete_evidence(fault):
    scope, rows, claims = evidence()
    if fault == "foreign_evidence":
        claims[0]["evidence_ids"] = ["e0", "foreign"]
    elif fault == "window":
        claims[0]["window_days"] = 180
    elif fault == "batch":
        claims[0]["batch_id"] = str(uuid4())
    elif fault == "count":
        claims[0]["candidate_count"] = 1
    elif fault == "winner":
        claims[0].update(claim_code="WINNER_PROFIT", value_text="42")
    else:
        claims.append(dict(claims[0]))
    with pytest.raises(PlanRejected):
        catalog_for(scope, rows, claims)


@pytest.mark.parametrize("fault", ["prose", "foreign_id", "duplicate_id", "new_number"])
def test_generated_sentence_cannot_invent_claims(fault):
    scope, rows, claims = evidence()
    catalog = catalog_for(scope, rows, claims)
    selected = list(catalog.values())
    raw = {"summary": sentence(selected), "claim_ids": list(catalog)}
    if fault == "prose":
        raw["summary"] = "他们必然能持续赚钱。"
    elif fault == "foreign_id":
        raw["claim_ids"] = ["R_other_request"]
    elif fault == "duplicate_id":
        raw["claim_ids"] *= 2
    else:
        raw["summary"] = "胜率达到99%。"
    with pytest.raises(PlanRejected):
        validate_summary(raw, catalog, scope)


async def test_new_q4_q5_q6_order_and_source(client, chat, wallets):
    client.headers["Accept-Language"] = "zh"
    session = uuid4()
    a = (await chat(client, q4(wallets[0]), session)).json()
    b = (await chat(client, Q5, session)).json()
    c = (await chat(client, q6(wallets[1]), session)).json()
    assert [r["code"] for r in (a, b, c)] == ["OK"] * 3
    assert b["meta"]["source_request_id"] == a["request_id"]
    assert c["meta"]["source_request_id"] is None
    assert [r["meta"]["window_days"] for r in (a, b, c)] == [30, 30, 180]
    assert [r["scenario"] for r in (a, b, c)] == ["similar_short", "similar_rerank", "similar_steady"]
    assert {i["wallet_address"] for i in b["data"]["items"]} == {
        i["wallet_address"] for i in a["data"]["items"]
    }
    for out in (a, b, c):
        assert out["meta"]["rag_mode"] == "baseline"
        assert out["analysis"]["summary"].endswith("。")
        assert out["analysis"]["summary"].count("。") == 1
    assert b["analysis"]["evidence_ids"] == [b["data"]["items"][0]["evidence_id"]]


async def test_explicit_q4_does_not_fall_back_to_q6(client, chat, wallets):
    session = uuid4()
    assert (await chat(client, q6(wallets[0]), session)).json()["code"] == "OK"
    result = (await chat(client, Q5, session)).json()
    assert result["code"] == "NEEDS_CLARIFICATION" and result["data"] is None


@pytest.mark.parametrize("failure", ["timeout", "fabrication"])
@pytest.mark.parametrize("question", ["Q4", "Q6"])
async def test_summary_failure_preserves_verified_list(settings, chat, wallets, failure, question):
    class FailingModel(MockModel):
        async def json(self, purpose, payload, deadline):
            if purpose == "rag_summary":
                if failure == "timeout":
                    raise ModelFailure("MODEL_TIMEOUT")
                return {"summary": "本组钱包保证盈利。", "claim_ids": [payload["claims"][0]["claim_id"]]}
            return await super().json(purpose, payload, deadline)

    app = create_app(settings, FailingModel())
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test", headers={"x-api-key": "test-a"}
        ) as client,
    ):
        result = (await chat(client, q4(wallets[0]) if question == "Q4" else q6(wallets[0]))).json()
    assert result["status"] == "partial" and result["analysis"] is None
    assert result["data"]["items"] and "保证盈利" not in str(result)
    assert result["code"] == ("MODEL_TIMEOUT" if failure == "timeout" else "LLM_INVALID_JSON")


async def test_sql_group_rules_require_full_coverage(client, wallets):
    repository = client.app.state.service.repository
    snapshot = await repository.snapshot()
    scope = Scope(
        "alice",
        str(uuid4()),
        str(uuid4()),
        "similar_wallet",
        "similar_short",
        str(snapshot["batch_id"]),
        30,
        wallet_address=wallets[0],
        limit=1,
    )
    rows = await repository.query("similar_wallets", scope)
    claims = await repository.rag_claims(scope, rows)
    assert [c["claim_code"] for c in claims] == ["GROUP_INSUFFICIENT"]
    analysis = validate_summary(
        await MockModel().json("rag_summary", {"claims": list(catalog_for(scope, rows, claims).values())}, 0),
        catalog_for(scope, rows, claims),
        scope,
    )
    assert analysis["verdict"] == "undetermined"


async def test_baseline_evaluation_round(client, database, wallets):
    """One baseline round only; export a truthful pending second phase when requested."""
    case = Case(
        case_id="RAG_Q4_Q5_Q6",
        scenario="rag_baseline",
        turns=[
            Turn(
                question_id="Q4",
                message=q4(wallets[0]),
                expected=Expected(
                    scenario="similar_short",
                    window_days=30,
                    sql_oracle="similar",
                    target_window=30,
                    wallet_address=wallets[0],
                ),
            ),
            Turn(
                question_id="Q5",
                message=Q5,
                expected=Expected(
                    scenario="similar_rerank",
                    window_days=30,
                    sql_oracle="rerank",
                    target_window=30,
                    source_turn=0,
                ),
            ),
            Turn(
                question_id="Q6",
                message=q6(wallets[1]),
                expected=Expected(
                    scenario="similar_steady",
                    window_days=180,
                    sql_oracle="similar",
                    target_window=180,
                    wallet_address=wallets[1],
                ),
            ),
        ],
    )
    result = await run_rounds(
        client,
        database["role"]("eval"),
        {
            "model_mode": "mock",
            "reasoner_model_id": "offline-stub-v1",
            "rag_mode": "baseline",
            "assurance": "contract_smoke",
            "policy_version": "rag-claims-v1",
        },
        "rag-baseline-" + uuid4().hex,
        rounds=1,
        cases=[case],
        dataset_version="rag-baseline-v2",
    )
    assert result["score_summary"]["passed_questions"] == 3
    assert result["score_summary"]["gate_verdict"] == "PASS"
    report = os.environ.get("SM_RAG_BASELINE_REPORT")
    if report:
        Path(report).write_text(
            json.dumps(
                {
                    "baseline": result,
                    "assurance": "Real isolated PostgreSQL/pgvector, synthetic wallet data and MockModel; not live LLM quality evaluation",
                    "optimized": {"status": "pending_implementation", "executed": False},
                },
                ensure_ascii=False,
                indent=2,
            )
        )


async def test_new_wording_binds_q4_source_without_database(wallets):
    import time

    source_id, other_id, batch = uuid4(), uuid4(), str(uuid4())
    repository = SimpleNamespace(snapshot=AsyncMock(return_value={"batch_id": batch}))
    sessions = SimpleNamespace(
        source=AsyncMock(
            return_value=(
                {"batch_id": batch},
                {"scenario": "similar_short", "window_days": 30, "wallet_ref": wallets[0]},
                tuple(wallets[1:4]),
            )
        )
    )
    router = Router(SimpleNamespace(json_retries=1), MockModel(), repository, sessions)
    recent = [
        {"request_id": other_id, "context_summary": {"scenario": "similar_steady", "window_days": 180}},
        {"request_id": source_id, "context_summary": {"scenario": "similar_short", "window_days": 30}},
    ]
    request = ChatRequest(request_id=uuid4(), session_id=uuid4(), message=Q5)
    scope = await router.resolve(request, "alice", None, recent, time.monotonic() + 10)
    assert scope.candidate_set_ref == str(source_id) and scope.window_days == 30
    assert scope.candidate_ids == tuple(wallets[1:4])
    sessions.source.assert_awaited_once_with(None, "alice", request.session_id, source_id)
    repository.snapshot.assert_awaited_once_with(batch)


async def test_new_wording_cannot_replace_missing_q4_with_q6():
    import time

    repository = SimpleNamespace(snapshot=AsyncMock())
    sessions = SimpleNamespace(source=AsyncMock())
    router = Router(SimpleNamespace(json_retries=1), MockModel(), repository, sessions)
    request = ChatRequest(request_id=uuid4(), session_id=uuid4(), message=Q5)
    from smart_money_agent.errors import AgentError

    with pytest.raises(AgentError) as error:
        await router.resolve(
            request,
            "alice",
            None,
            [{"request_id": uuid4(), "context_summary": {"scenario": "similar_steady", "window_days": 180}}],
            time.monotonic() + 10,
        )
    assert error.value.code == "NEEDS_CLARIFICATION"
    sessions.source.assert_not_awaited()


@pytest.mark.parametrize(
    "question,scenario,window",
    [
        (q4(), "similar_short", 30),
        (q6(), "similar_steady", 180),
    ],
)
async def test_exact_user_questions_route_with_valid_addresses(question, scenario, window):
    import time

    repository = SimpleNamespace(snapshot=AsyncMock(return_value={"batch_id": str(uuid4())}))
    router = Router(SimpleNamespace(json_retries=1), MockModel(), repository, SimpleNamespace())
    request = ChatRequest(request_id=uuid4(), session_id=uuid4(), message=question)
    scope = await router.resolve(request, "alice", None, [], time.monotonic() + 10)
    assert scope.scenario == scenario and scope.window_days == window and scope.limit == 5


@pytest.mark.parametrize("code,value", [("WINNER_LOSS", "-10.00"), ("WINNER_PROFIT", "42.00")])
async def test_winner_summary_is_grounded_and_keeps_loss(code, value):
    from dataclasses import replace

    scope, rows, _ = evidence()
    scope = replace(scope, scenario="similar_rerank", candidate_ids=tuple(r["wallet_address"] for r in rows))
    claims = [
        {
            "claim_code": code,
            "value_text": value,
            "evidence_ids": [rows[0]["evidence_id"]],
            "batch_id": scope.batch_id,
            "window_days": 30,
            "candidate_count": len(rows),
        }
    ]
    catalog = catalog_for(scope, rows, claims)
    result = await MockModel().json("rag_summary", {"claims": list(catalog.values())}, 0)
    analysis = validate_summary(result, catalog, scope)
    assert value in analysis["summary"]
    assert analysis["evidence_ids"] == [rows[0]["evidence_id"]]
    assert ("仍然亏损" in analysis["summary"]) == (code == "WINNER_LOSS")


def test_renumbered_evaluation_datasets_keep_source_indices():
    from smart_money_agent.evaluation import mock_cases, nine_question_case

    single_cases = mock_cases()
    assert [c.case_id for c in single_cases[:9]] == [f"Q{i}" for i in range(1, 10)]
    assert single_cases[4].scenario == "similar_rerank"
    assert len(single_cases[4].turns) == 2
    assert single_cases[4].turns[-1].expected.source_turn == 0
    assert single_cases[5].scenario == "similar_steady"
    turns = nine_question_case().turns
    assert [t.expected.scenario for t in turns[3:6]] == ["similar_short", "similar_rerank", "similar_steady"]
    assert [t.expected.window_days for t in turns[3:6]] == [30, 30, 180]
    assert turns[4].expected.source_turn == 3
    path = Path(__file__).parents[1] / "evaluation/rag_cases_v2.json"
    cases = [Case.model_validate(case) for case in json.loads(path.read_text())]
    assert [t.question_id for t in cases[0].turns] == ["Q4", "Q5", "Q6"]
    assert [t.expected.scenario for t in cases[0].turns] == [
        "similar_short",
        "similar_rerank",
        "similar_steady",
    ]
    assert cases[0].turns[1].expected.source_turn == 0
