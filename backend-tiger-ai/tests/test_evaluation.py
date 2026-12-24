"""阶段8（11.5.1）：真实评测表与冻结 SQL 真值，默认模拟业务模型。
阅读链路：run_cases → 冻结批次/题集/配置 → _case → /v1/chat
→ _numeric_oracle → _question_grades → _summaries → evaluation 表。
接口返回成功不等于评测通过；排序、数值、批次均由独立 SQL 复核。
"""

from uuid import uuid4
import httpx
import psycopg
import pytest
from smart_money_agent.evaluation import Case, Turn, Expected, mock_cases, run_cases

CONFIG = {
    "model_mode": "mock",
    "reasoner_model_id": "offline-stub-v1",
    "assurance": "contract_smoke",
    "policy_version": "p0-v1",
}


def small_case():
    return Case(
        case_id="UNKNOWN",
        scenario="unknown",
        turns=[Turn(message="介绍一下明天的天气", expected=Expected(code="UNKNOWN_INTENT"))],
    )


async def test_evaluator_nine_questions_and_security(client, database, wallets):
    result = await run_cases(
        client, database["role"]("eval"), mock_cases(wallets[0]), CONFIG, "eval-" + uuid4().hex
    )
    assert result["assurance"] == "contract_smoke"
    assert [s for s in result["summaries"] if s["scope_key"] == "overall"] == [
        {
            "scope_key": "overall",
            "expected_count": 11,
            "passed_count": 11,
            "pass_rate": "1.00000000000000000000",
            "gate_verdict": "PASS",
        }
    ]
    async with await psycopg.AsyncConnection.connect(database["admin"]) as conn:
        rows = await (
            await conn.execute(
                "SELECT d.case_id,r.status,r.assertion_results FROM smart_money.eval_results r JOIN smart_money.eval_dataset d USING(case_version_id) WHERE r.run_id=%s ORDER BY d.case_id",
                (result["run_id"],),
            )
        ).fetchall()
        assert len(rows) == 11 and all(row[1] == "passed" for row in rows), rows
        assert any(c["name"] == "source_only_pnl_order" for row in rows if row[0] == "Q5" for c in row[2])
        q3_checks = next(row[2] for row in rows if row[0] == "Q3")
        assert all(c["passed"] for c in q3_checks)
        assert {"exact_sql_rank", "sequential_ranks", "sql_win_rate_percent_0"} <= {c["name"] for c in q3_checks}


async def test_run_key_cannot_overwrite_history(client, database):
    key = "once-" + uuid4().hex
    version = "dataset-" + uuid4().hex
    first = await run_cases(
        client, database["role"]("eval"), [small_case()], CONFIG, key, dataset_version=version
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        await run_cases(
            client, database["role"]("eval"), [small_case()], CONFIG, key, dataset_version=version
        )
    async with await psycopg.AsyncConnection.connect(database["admin"]) as conn:
        assert (
            await (
                await conn.execute(
                    "SELECT count(*) FROM smart_money.eval_results WHERE run_id=%s", (first["run_id"],)
                )
            ).fetchone()
        )[0] == 1
        assert (
            await (
                await conn.execute("SELECT count(*) FROM smart_money.eval_runs WHERE run_key=%s", (key,))
            ).fetchone()
        )[0] == 1


async def test_changed_dataset_requires_new_version(client, database):
    version = "dataset-" + uuid4().hex
    await run_cases(
        client,
        database["role"]("eval"),
        [small_case()],
        CONFIG,
        "base-" + uuid4().hex,
        dataset_version=version,
    )
    case = small_case()
    case.turns[0].message = "再介绍一下明天的天气"
    with pytest.raises(ValueError, match="dataset version is frozen"):
        await run_cases(
            client,
            database["role"]("eval"),
            [case],
            CONFIG,
            "changed-" + uuid4().hex,
            dataset_version=version,
        )


async def test_frozen_run_cannot_change_snapshot_or_config(client, database):
    result = await run_cases(
        client,
        database["role"]("eval"),
        [small_case()],
        CONFIG,
        "frozen-" + uuid4().hex,
        dataset_version="dataset-" + uuid4().hex,
    )
    async with await psycopg.AsyncConnection.connect(database["role"]("eval"), autocommit=True) as conn:
        with pytest.raises(psycopg.errors.RaiseException):
            await conn.execute(
                "UPDATE smart_money.eval_runs SET config_snapshot='{}' WHERE run_id=%s", (result["run_id"],)
            )
        with pytest.raises(psycopg.errors.RaiseException):
            await conn.execute(
                "UPDATE smart_money.eval_runs SET dataset_manifest='[]' WHERE run_id=%s", (result["run_id"],)
            )


async def test_paired_run_rejects_uncontrolled_config_changes(client, database):
    version = "dataset-" + uuid4().hex
    base = await run_cases(
        client,
        database["role"]("eval"),
        [small_case()],
        CONFIG,
        "base-" + uuid4().hex,
        dataset_version=version,
    )
    candidate = await run_cases(
        client,
        database["role"]("eval"),
        [small_case()],
        {**CONFIG, "reasoner_model_id": "candidate-stub"},
        "candidate-" + uuid4().hex,
        dataset_version=version,
        compare_to_run_id=base["run_id"],
    )
    assert candidate["regressions"] == []
    with pytest.raises(ValueError, match="nonexperimental"):
        await run_cases(
            client,
            database["role"]("eval"),
            [small_case()],
            {**CONFIG, "network_retries": 0},
            "bad-" + uuid4().hex,
            dataset_version=version,
            compare_to_run_id=base["run_id"],
        )


async def test_transport_errors_remain_in_frozen_denominator(database):
    def fail(request):
        raise httpx.ConnectError("private provider details", request=request)

    cases = [small_case(), small_case().model_copy(update={"case_id": "UNKNOWN_2"})]
    async with httpx.AsyncClient(transport=httpx.MockTransport(fail), base_url="http://127.0.0.1") as client:
        result = await run_cases(
            client,
            database["role"]("eval"),
            cases,
            CONFIG,
            "errors-" + uuid4().hex,
            dataset_version="dataset-" + uuid4().hex,
        )
    assert result["summaries"][0]["expected_count"] == 2
    assert result["summaries"][0]["passed_count"] == 0 and result["summaries"][0]["gate_verdict"] == "FAIL"
    async with await psycopg.AsyncConnection.connect(database["admin"]) as conn:
        rows = await (
            await conn.execute(
                "SELECT status,score,assertion_results FROM smart_money.eval_results WHERE run_id=%s",
                (result["run_id"],),
            )
        ).fetchall()
        assert len(rows) == 2 and all(row[0] == "error" and row[1] == 0 for row in rows)
        assert "private provider" not in str(rows)


class TamperClient:
    def __init__(self, client, mode):
        self.client, self.mode = client, mode

    async def post(self, *args, **kwargs):
        response = await self.client.post(*args, **kwargs)
        body = response.json()
        if self.mode == "numeric":
            body["data"]["items"][0]["pnl_sol"] = "999999.000000000000"
        elif self.mode == "win_rate_order":
            body["data"]["items"].reverse()
        elif self.mode == "win_rate_percent":
            body["data"]["items"][0]["win_rate_percent"] = "123.45"
        else:
            body["meta"]["batch_id"] = str(uuid4())
        return httpx.Response(response.status_code, json=body)


@pytest.mark.parametrize("mode,assertion", [
    ("win_rate_order", "exact_sql_rank"), ("win_rate_percent", "sql_win_rate_percent_0")
])
async def test_q3_evaluation_detects_wrong_order_and_percentage(client, database, wallets, mode, assertion):
    result = await run_cases(
        TamperClient(client, mode), database["role"]("eval"), [mock_cases(wallets[0])[2]], CONFIG,
        "q3-tamper-" + uuid4().hex, dataset_version="q3-tamper-" + uuid4().hex,
    )
    assert result["summaries"][0]["gate_verdict"] == "FAIL"
    async with await psycopg.AsyncConnection.connect(database["admin"]) as conn:
        checks = (await (await conn.execute(
            "SELECT assertion_results FROM smart_money.eval_results WHERE run_id=%s", (result["run_id"],)
        )).fetchone())[0]
    assert any(c["name"] == assertion and not c["passed"] for c in checks)


@pytest.mark.parametrize("mode,assertion", [("numeric", "sql_values_0"), ("snapshot", "frozen_batch")])
async def test_frozen_sql_oracle_detects_numeric_or_snapshot_tampering(
    client, database, wallets, mode, assertion
):
    result = await run_cases(
        TamperClient(client, mode),
        database["role"]("eval"),
        [mock_cases(wallets[0])[0]],
        CONFIG,
        "tamper-" + uuid4().hex,
        dataset_version="dataset-" + uuid4().hex,
    )
    assert result["summaries"][0]["gate_verdict"] == "FAIL"
    async with await psycopg.AsyncConnection.connect(database["admin"]) as conn:
        checks = (
            await (
                await conn.execute(
                    "SELECT assertion_results FROM smart_money.eval_results WHERE run_id=%s",
                    (result["run_id"],),
                )
            ).fetchone()
        )[0]
        assert any(c["name"] == assertion and c["passed"] is False for c in checks)


async def test_config_does_not_persist_credentials():
    with pytest.raises(ValueError, match="unsupported fields"):
        await run_cases(
            None, "unused", [small_case()], {**CONFIG, "api_key": "should-not-be-persisted"}, "secret"
        )
