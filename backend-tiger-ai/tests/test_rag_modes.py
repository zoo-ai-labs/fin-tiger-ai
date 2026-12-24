"""Both RAG modes: real SQL stages, source isolation and paired evaluation."""

from contextlib import asynccontextmanager
from decimal import Decimal
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
from pydantic import ValidationError
import pytest

from smart_money_agent.api import create_app
from smart_money_agent.evaluation import Case, Expected, Turn, _safe_config, run_rounds
from smart_money_agent.models import ChatRequest
from smart_money_agent.questions import q4, legacy_steady as q6, LEGACY_RERANK as Q5
from smart_money_agent.settings import Settings
from smart_money_agent.storage import Repository
from test_rag import rag_batch as rag_batch, scope_for


@pytest.mark.parametrize(
    "enabled,alias,expected",
    [
        (None, "baseline", "baseline"),
        (None, "optimized", "optimized"),
        (False, "optimized", "baseline"),
        (True, "baseline", "optimized"),
    ],
)
def test_switch_is_authoritative(enabled, alias, expected):
    settings = Settings(
        _env_file=None,
        reader_dsn="unused",
        session_dsn="unused",
        rag_optimization_enabled=enabled,
        rag_mode=alias,
    )
    assert settings.rag_mode == expected
    assert settings.rag_optimization_enabled == (expected == "optimized")
    settings.validate_deployment()
    assert settings.rag_mode == expected


def test_process_switch_overrides_legacy_dotenv(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("AGENT_RAG_MODE=baseline\n")
    monkeypatch.setenv("AGENT_RAG_OPTIMIZATION_ENABLED", "true")
    settings = Settings(_env_file=env, reader_dsn="unused", session_dsn="unused")
    assert settings.rag_mode == "optimized"


@pytest.mark.parametrize(
    "field,value",
    [
        ("rag_candidate_limit", 101),
        ("rag_candidate_limit", 0),
        ("rag_min_style_similarity", -0.1),
        ("rag_min_style_similarity", float("nan")),
    ],
)
def test_retrieval_budget_and_threshold_are_bounded(field, value):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, reader_dsn="unused", session_dsn="unused", **{field: value})


def test_request_cannot_toggle_server_mode():
    with pytest.raises(ValidationError):
        ChatRequest(request_id=uuid4(), session_id=uuid4(), message=q4(), rag_optimization_enabled=True)
    with pytest.raises(ValueError, match="conflicts"):
        _safe_config({"model_mode": "mock", "rag_mode": "baseline", "rag_optimization_enabled": True})


@pytest.mark.parametrize("mode", ["baseline", "optimized"])
async def test_real_repository_selects_distinct_templates_and_parameters(mode):
    repo = Repository(
        SimpleNamespace(
            settings=SimpleNamespace(
                rag_mode=mode, minimum_closes=20, rag_candidate_limit=20, rag_min_cosine_similarity=-1
            )
        )
    )
    repo.snapshot = AsyncMock(return_value={"feature_version": "v1"})
    repo.select = AsyncMock(side_effect=[[{"exists": 1}], []])
    await repo.query("similar_wallets", scope_for(str(uuid4()), "target"))
    sql, params = repo.select.call_args_list[-1].args
    assert ("query_variants AS" in sql) == (mode == "optimized")
    assert ("candidate_limit" in params) == (mode == "optimized")
    assert ("min_cosine_similarity" in params) == (mode == "optimized")
    assert repo.template_names["similar_wallets"] == (
        "similar_optimized.sql" if mode == "optimized" else "similar.sql"
    )


@asynccontextmanager
async def mode_client(settings, enabled):
    config = settings.model_copy(update={"rag_optimization_enabled": enabled})
    app = create_app(config)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"x-api-key": "test-a"},
        ) as client,
    ):
        yield client, app


@pytest.mark.parametrize("enabled", [False, True])
async def test_both_modes_execute_q4_q5_q6_with_original_source(settings, chat, wallets, enabled):
    async with mode_client(settings, enabled) as (client, _):
        session = uuid4()
        answers = []
        for question in [q4(wallets[0]), Q5, q6(wallets[1])]:
            answers.append((await chat(client, question, session)).json())
    assert [a["code"] for a in answers] == ["OK"] * 3, answers
    assert [a["meta"]["window_days"] for a in answers] == [30, 30, 180]
    assert all(a["meta"]["rag_mode"] == ("optimized" if enabled else "baseline") for a in answers)
    assert answers[1]["meta"]["source_request_id"] == answers[0]["request_id"]
    original = {i["wallet_address"] for i in answers[0]["data"]["items"]}
    assert {i["wallet_address"] for i in answers[1]["data"]["items"]} == original
    for answer in answers:
        assert answer["analysis"]["summary"] and answer["analysis"]["evidence_ids"]
    for answer in (answers[0], answers[2]):
        diagnostics = answer["meta"]["rag_diagnostics"]
        assert bool(diagnostics) == enabled
        if enabled:
            assert diagnostics["query_count"] == 2 and diagnostics["returned_count"] == len(
                answer["data"]["items"]
            )


async def test_mode_switch_requires_fresh_q4_in_same_session(settings, chat, wallets):
    session = uuid4()
    async with mode_client(settings, False) as (client, _):
        source = (await chat(client, q4(wallets[0]), session)).json()
        assert source["code"] == "OK"
    async with mode_client(settings, True) as (client, _):
        rejected = (await chat(client, Q5, session)).json()
        assert rejected["code"] == "NEEDS_CLARIFICATION" and rejected["data"] is None
        fresh = (await chat(client, q4(wallets[0]), session)).json()
        result = (await chat(client, Q5, session)).json()
        assert result["code"] == "OK" and result["meta"]["source_request_id"] == fresh["request_id"]


@pytest.mark.parametrize("window",[30,180])
async def test_optimized_never_relaxes_required_filters(settings,wallets,rag_batch,window):
    batch=await rag_batch('filters')
    async with mode_client(settings,True) as (_,app):
        rows=await app.state.service.repository.query('similar_wallets',scope_for(batch,wallets[0],window))
    assert rows and not {r['wallet_address'] for r in rows}&{wallets[0],wallets[4],wallets[5]}
    assert all(str(r['batch_id'])==batch and r['window_days']==window and r['eligible'] and not r['is_blocked'] for r in rows)


@pytest.mark.parametrize("window",[30,180])
async def test_optimized_candidate_union_preserves_exact_cosine_ranking(settings,database,wallets,rag_batch,window):
    batch=await rag_batch('bm25')
    answers=[]
    for enabled in [False,True]:
        async with mode_client(settings,enabled) as (_,app):
            answers.append(await app.state.service.repository.query('similar_wallets',scope_for(batch,wallets[0],window)))
    assert [(r['wallet_address'],r['similarity']) for r in answers[0]]==[(r['wallet_address'],r['similarity']) for r in answers[1]]
    diag=answers[1][0]['retrieval_diagnostics']
    assert diag['policy_version']=='metrics4-filter-v1' and diag['query_count']==2
    assert diag['fused_candidates']>=len(answers[1])
    assert all('final_score' not in r and 'style_similarity' not in r for r in answers[1])


async def test_optimized_threshold_can_return_fewer_candidates(settings,wallets,rag_batch):
    batch=await rag_batch('bm25')
    config=settings.model_copy(update={'rag_min_cosine_similarity':1.0})
    async with mode_client(config,True) as (_,app):
        rows=await app.state.service.repository.query('similar_wallets',scope_for(batch,wallets[0]))
    assert len(rows)<5 and all(Decimal(r['similarity'])>=1 for r in rows)


async def test_baseline_and_optimized_paired_evaluation(settings, database, wallets):
    case = Case(
        case_id="RAG_Q4_Q5_Q6",
        scenario="rag_modes",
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
    reports = []
    for enabled in (False, True):
        async with mode_client(settings, enabled) as (client, _):
            report = await run_rounds(
                client,
                database["role"]("eval"),
                {
                    "model_mode": "mock",
                    "reasoner_model_id": "offline-stub-v1",
                    "rag_mode": "optimized" if enabled else "baseline",
                    "rag_optimization_enabled": enabled,
                    "rag_candidate_limit": 20,
                    "rag_min_style_similarity": 0.35,
                    "assurance": "contract_smoke",
                    "policy_version": "metrics4-filter-v1",
                },
                "rag-modes-" + uuid4().hex,
                rounds=1,
                cases=[case],
                dataset_version="rag-modes-v1",
                compare_to_group_id=reports[0]["group_run_id"] if reports else None,
            )
        assert report["score_summary"]["passed_questions"] == 3, report
        reports.append(report)
    output = os.environ.get("SM_RAG_MODES_REPORT")
    if output:
        Path(output).write_text(
            json.dumps(
                {
                    "assurance": "contract_smoke; real isolated PostgreSQL/pgvector, synthetic facts and MockModel; no live LLM quality claim",
                    "baseline": reports[0],
                    "optimized": reports[1],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
