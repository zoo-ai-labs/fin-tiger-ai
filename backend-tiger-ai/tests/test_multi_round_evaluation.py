"""阶段9（11.5.1）：完整九问多轮评测，使用真实评测表。
阅读链路：run_rounds → 冻结组计划 → 每轮 run_cases → _case/_numeric_oracle
→ _question_grades → _store_group_summaries/_group_reports。
每轮独立会话；失败或中断不能缩小冻结分母；默认模型与数据来源为模拟。
"""

import asyncio
from decimal import Decimal
from uuid import uuid4

import httpx
import psycopg
import pytest
from pydantic import ValidationError
from smart_money_agent.evaluation import (
    Case,
    Expected,
    Turn,
    nine_question_case,
    run_cases,
    run_rounds,
    validate_round_count,
)

CONFIG = {
    "model_mode": "mock",
    "reasoner_model_id": "offline-stub-v1",
    "assurance": "contract_smoke",
    "policy_version": "p0-v1",
}


def simple_case(*, question_count=1, quality=None):
    return Case(
        case_id="SIMPLE",
        scenario="unknown",
        turns=[
            Turn(
                question_id=f"Q{i + 1}",
                message="介绍一下明天的天气",
                expected=Expected(code="UNKNOWN_INTENT", quality=quality or {}),
            )
            for i in range(question_count)
        ],
    )


class RecordingClient:
    def __init__(self, client):
        self.client = client
        self.requests = []

    async def post(self, *args, **kwargs):
        self.requests.append(kwargs["json"])
        return await self.client.post(*args, **kwargs)


class TestMultiRoundEvaluation:
    @pytest.mark.parametrize("rounds", [0, -1, 101, 1.5, True, "3", None])
    def test_invalid_round_count_is_rejected(self, rounds):
        with pytest.raises(ValueError, match="rounds must be an integer"):
            validate_round_count(rounds)

    @pytest.mark.parametrize("rounds", [1, 2, 3])
    def test_requested_round_count_is_supported(self, rounds):
        assert validate_round_count(rounds) == rounds

    def test_default_suite_is_exactly_nine_contextual_questions(self):
        case = nine_question_case()
        assert [t.question_id for t in case.turns] == [f"Q{i}" for i in range(1, 10)]
        assert case.turns[2].message == "最近30天Solana胜率TOP5的钱包地址？"
        assert case.turns[2].expected.scenario == "top_win_rate"
        assert case.turns[2].expected.sql_oracle == "win_rate"
        assert case.turns[2].expected.window_days == 30
        assert case.turns[4].expected.source_turn == 3
        assert case.turns[4].expected.window_days == 30
        assert case.turns[5].expected.scenario == "similar_steady"
        assert case.turns[6].expected.scenario == "metric_definitions"
        assert case.turns[6].expected.sql_oracle == "definitions"
        assert not case.turns[6].parameters.model_dump(exclude_none=True)
        assert case.turns[7].parameters.window_days == case.turns[7].expected.window_days == 180
        assert "3句话" in case.turns[7].message

    def test_duplicate_question_labels_are_rejected(self):
        case = simple_case(question_count=2).model_dump()
        case["turns"][1]["question_id"] = "Q1"
        with pytest.raises(ValidationError, match="question_id must be unique"):
            Case.model_validate(case)

    @pytest.mark.parametrize("rounds", [1, 2, 3])
    async def test_nine_question_answers_scores_and_round_totals(self, client, database, rounds):
        recorder = RecordingClient(client)
        result = await run_rounds(
            recorder, database["role"]("eval"), CONFIG, "nine-" + uuid4().hex, rounds=rounds
        )
        assert result["round_count"] == rounds and len(result["rounds"]) == rounds
        assert len(recorder.requests) == 9 * rounds
        assert len({r["request_id"] for r in recorder.requests}) == 9 * rounds
        assert len({r["session_id"] for r in recorder.requests}) == rounds
        assert result["score_summary"]["expected_questions"] == 9 * rounds
        assert result["score_summary"]["passed_questions"] == 9 * rounds, [
            (q["question_id"], q["answer"].get("code"), [a for a in q["assertions"] if not a["passed"]])
            for r in result["rounds"]
            for q in r["question_scores"]
            if not q["passed"]
        ]
        assert Decimal(result["score_summary"]["total_score"]) == 9 * rounds
        assert Decimal(result["score_summary"]["score_percent"]) == 100
        assert result["score_summary"]["gate_verdict"] == "PASS"
        assert [q["question_id"] for q in result["question_summaries"]] == [f"Q{i}" for i in range(1, 10)]
        for summary in result["question_summaries"]:
            assert summary["evaluated_rounds"] == rounds and summary["passed_rounds"] == rounds
            assert Decimal(summary["average_score"]) == 1
        for report in result["rounds"]:
            questions = report["question_scores"]
            assert len(questions) == 9
            assert [q["question_id"] for q in questions] == [f"Q{i}" for i in range(1, 10)]
            assert len({q["answer"]["session_id"] for q in questions}) == 1
            assert all(q["passed"] and Decimal(q["score"]) == 1 for q in questions)
            assert questions[4]["answer"]["meta"]["window_days"] == 30
            source_ids = {x["wallet_address"] for x in questions[3]["answer"]["data"]["items"]}
            assert source_ids == {x["wallet_address"] for x in questions[4]["answer"]["data"]["items"]}
            assert all(q["question"] and q["answer"] and q["assertions"] for q in questions)
        async with await psycopg.AsyncConnection.connect(database["admin"]) as conn:
            children = await (
                await conn.execute(
                    "SELECT config_snapshot,status FROM smart_money.eval_runs WHERE config_snapshot->>'group_run_id'=%s ORDER BY (config_snapshot->>'round_number')::integer",
                    (result["group_run_id"],),
                )
            ).fetchall()
            assert len(children) == rounds and all(r[1] == "completed" for r in children)
            rows = await (
                await conn.execute(
                    "SELECT scope_key,expected_count,passed_count FROM smart_money.eval_summaries WHERE run_id=%s",
                    (result["group_run_id"],),
                )
            ).fetchall()
            assert ("questions", 9 * rounds, 9 * rounds) in rows

    async def test_soft_quality_can_receive_partial_credit(self, client, database):
        result = await run_cases(
            client,
            database["role"]("eval"),
            [simple_case(quality={"message": "reviewed alternative wording"})],
            CONFIG,
            "partial-" + uuid4().hex,
            dataset_version="partial-" + uuid4().hex,
        )
        question = result["question_scores"][0]
        assert 0 < Decimal(question["score"]) < 1 and question["passed"] is False
        assert Decimal(question["score"]) == Decimal("0.75")
        assert Decimal(result["score_summary"]["score_percent"]) == 75
        assert result["summaries"][0]["gate_verdict"] == "FAIL"
        async with await psycopg.AsyncConnection.connect(database["admin"]) as conn:
            score = (
                await (
                    await conn.execute(
                        "SELECT score FROM smart_money.eval_results WHERE run_id=%s", (result["run_id"],)
                    )
                ).fetchone()
            )[0]
            assert score == Decimal(".75")

    async def test_hard_failure_zeros_score_even_with_many_passing_checks(self, client, database):
        case = simple_case()
        case.turns[0].expected.code = "OK"
        result = await run_rounds(
            client,
            database["role"]("eval"),
            CONFIG,
            "hard-" + uuid4().hex,
            rounds=2,
            cases=[case],
            dataset_version="hard-" + uuid4().hex,
        )
        assert result["score_summary"]["expected_questions"] == 2
        assert Decimal(result["score_summary"]["total_score"]) == 0
        assert result["score_summary"]["gate_verdict"] == "FAIL"
        assert all(Decimal(r["question_scores"][0]["score"]) == 0 for r in result["rounds"])

    async def test_failed_question_does_not_remove_later_answers(self, client, database):
        class FailOne(RecordingClient):
            async def post(self, *args, **kwargs):
                if len(self.requests) == 1:
                    self.requests.append(kwargs["json"])
                    raise httpx.ConnectError("must remain redacted")
                return await super().post(*args, **kwargs)

        wrapper = FailOne(client)
        result = await run_rounds(
            wrapper,
            database["role"]("eval"),
            CONFIG,
            "one-error-" + uuid4().hex,
            rounds=1,
            cases=[simple_case(question_count=3)],
            dataset_version="one-error-" + uuid4().hex,
        )
        questions = result["rounds"][0]["question_scores"]
        assert len(questions) == 3 and len(wrapper.requests) == 3
        assert [Decimal(q["score"]) for q in questions] == [1, 0, 1]
        assert "must remain redacted" not in str(result)
        assert (
            result["score_summary"]["expected_questions"] == 3
            and result["score_summary"]["passed_questions"] == 2
        )
        assert Decimal(result["score_summary"]["total_score"]) == 2

    async def test_group_identity_is_reserved_before_requests_and_cannot_be_reused(self, client, database):
        key = "repeat-" + uuid4().hex
        version = "repeat-" + uuid4().hex
        recorder = RecordingClient(client)
        first = await run_rounds(
            recorder,
            database["role"]("eval"),
            CONFIG,
            key,
            rounds=1,
            cases=[simple_case()],
            dataset_version=version,
        )
        assert len(recorder.requests) == 1
        with pytest.raises(psycopg.errors.UniqueViolation):
            await run_rounds(
                recorder,
                database["role"]("eval"),
                CONFIG,
                key,
                rounds=1,
                cases=[simple_case()],
                dataset_version=version,
            )
        assert len(recorder.requests) == 1
        async with await psycopg.AsyncConnection.connect(database["admin"]) as conn:
            assert (
                await (
                    await conn.execute(
                        "SELECT count(*) FROM smart_money.eval_runs WHERE run_id=%s", (first["group_run_id"],)
                    )
                ).fetchone()
            )[0] == 1

    async def test_baseline_compares_matching_round_numbers(self, client, database):
        version = "paired-" + uuid4().hex
        base = await run_rounds(
            client,
            database["role"]("eval"),
            CONFIG,
            "paired-base-" + uuid4().hex,
            rounds=2,
            cases=[simple_case()],
            dataset_version=version,
        )
        candidate = await run_rounds(
            client,
            database["role"]("eval"),
            {**CONFIG, "reasoner_model_id": "offline-candidate"},
            "paired-new-" + uuid4().hex,
            rounds=2,
            cases=[simple_case()],
            dataset_version=version,
            compare_to_group_id=base["group_run_id"],
        )
        assert candidate["regressions"] == []
        async with await psycopg.AsyncConnection.connect(database["admin"]) as conn:
            for old, new in zip(base["rounds"], candidate["rounds"]):
                paired = (
                    await (
                        await conn.execute(
                            "SELECT compare_to_run_id FROM smart_money.eval_runs WHERE run_id=%s",
                            (new["run_id"],),
                        )
                    ).fetchone()
                )[0]
                assert str(paired) == old["run_id"]
        with pytest.raises(ValueError, match="same round count"):
            await run_rounds(
                client,
                database["role"]("eval"),
                CONFIG,
                "bad-count-" + uuid4().hex,
                rounds=3,
                cases=[simple_case()],
                dataset_version=version,
                compare_to_group_id=base["group_run_id"],
            )

    async def test_interrupted_rounds_stay_in_frozen_denominator(self, client, database):
        class CancelSecond(RecordingClient):
            async def post(self, *args, **kwargs):
                if len(self.requests) == 1:
                    raise asyncio.CancelledError()
                return await super().post(*args, **kwargs)

        key = "cancelled-" + uuid4().hex
        with pytest.raises(asyncio.CancelledError):
            await run_rounds(
                CancelSecond(client),
                database["role"]("eval"),
                CONFIG,
                key,
                rounds=3,
                cases=[simple_case()],
                dataset_version="cancelled-" + uuid4().hex,
            )
        async with await psycopg.AsyncConnection.connect(database["admin"]) as conn:
            row = await (
                await conn.execute(
                    "SELECT r.status,s.expected_count,s.passed_count,s.gate_verdict FROM smart_money.eval_runs r JOIN smart_money.eval_summaries s USING(run_id) WHERE r.run_key=%s AND s.scope_key='questions'",
                    (key,),
                )
            ).fetchone()
            assert row == ("cancelled", 3, 1, "FAIL")
