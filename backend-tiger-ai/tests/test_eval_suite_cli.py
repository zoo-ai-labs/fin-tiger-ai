"""One-command pipeline, honest round tables and re-exportable artifacts."""

import asyncio
import csv
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from smart_money_agent import dataset_cli as ds
from smart_money_agent import experiment_cli as ex
from smart_money_agent import eval_suite_cli as suite


def example_report():
    metrics = ex.summary(
        [
            {"category": "TP", "forced": False, "executed": True},
            {"category": "FN", "forced": True, "executed": True},
        ]
    )
    runs = []
    for mode in ("optimized", "baseline"):
        runs.append(
            {
                "run_id": str(uuid4()),
                "run_key": "test:" + mode + ":1",
                "status": "completed",
                "config_snapshot": {"mode": mode, "round": 1, "questions": ["Q1", "Q10"]},
                "cases": [],
                "summaries": [{"scope_key": "overall", "metrics": metrics}],
            }
        )
    return {
        "runs": runs,
        "compatible": True,
        "aggregate": {
            mode: {"metrics": metrics, "valid_for_comparison": True} for mode in ("baseline", "optimized")
        },
    }


def test_round_names_counts_csv_markdown_and_percentages(tmp_path):
    data = example_report()
    result = suite.write_artifacts(data, tmp_path, "demo-001")
    assert [r["round_name"] for r in result["rows"]] == ["基线第1轮", "RAG优化第1轮"]
    assert result["rows"][0]["TP"] == 1 and result["rows"][0]["FN"] == 1
    directory = Path(result["directory"])
    with (directory / "rounds.csv").open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert list(rows[0]) == list(suite.CSV_FIELDS)
    assert rows[0]["accuracy"] == "0.5" and rows[0]["TP"] == "1" and rows[0]["FN"] == "1"
    assert rows[0]["f1"] == str(2 / 3)
    markdown = (directory / "summary.md").read_text()
    assert "50.00%" in markdown and "66.67%" in markdown and suite.POLICY_NOTE in markdown
    persisted = json.loads((directory / "report.json").read_text())
    assert persisted["suite"]["complete"] and persisted["runs"] == data["runs"]


def test_pending_and_zero_denominator_are_not_zero_or_fake_success(tmp_path):
    data = example_report()
    pending = data["runs"][0]
    pending.update(status="planned", summaries=[])
    data["aggregate"]["optimized"] = {"metrics": None, "valid_for_comparison": False}
    data["runs"][1]["summaries"][0]["metrics"] = ex.summary([{"category": "FN", "forced": True}])
    result = suite.write_artifacts(data, tmp_path, "partial", error_type="ValueError")
    assert not result["complete"]
    assert result["rows"][1]["TP"] is None and result["rows"][1]["total"] == 2
    assert result["rows"][0]["precision"] is None
    assert "N/A" in suite.table(result["rows"])
    assert "planned" in (Path(result["directory"]) / "summary.md").read_text()


@pytest.mark.parametrize("key", ["../escape", "/absolute", "a/b", "a|b", "=formula", "", "x" * 101])
def test_bad_group_names_cannot_escape_report_directory(key):
    with pytest.raises(ValueError):
        suite.check_run_key(key)


def test_automatic_names_are_unique():
    first, second = suite.new_run_key(), suite.new_run_key()
    assert first != second and first.startswith("suite-")
    assert suite.check_run_key(first) == first


async def test_existing_output_fails_before_database_or_freeze(tmp_path, monkeypatch):
    (tmp_path / "existing").mkdir()
    prepare = AsyncMock()
    monkeypatch.setattr(suite, "prepare", prepare)
    with pytest.raises(ValueError, match="already exists"):
        await suite.run_suite("unused", "unused", None, output_dir=tmp_path, run_key="existing")
    prepare.assert_not_called()


@pytest.fixture
async def suite_dataset(database, wallets):
    version = "suite-" + uuid4().hex
    await ex.setup(database["admin"])
    await ds.build(database["role"]("eval"), version, short=wallets[0], long=wallets[1])
    # Let the new entry point demonstrate automatic freezing.
    await ex.freeze(database["role"]("eval"), False)
    try:
        yield version
    finally:
        await ex.freeze(database["role"]("eval"), False)


async def test_all_baseline_rounds_then_optimized_real_api_and_every_round_metrics(
    database, settings, suite_dataset, tmp_path, monkeypatch
):
    calls = []
    actual_execute = ex.execute

    async def recorded(dsn, run_id, configuration, **kwargs):
        async with await ds.connect(dsn) as conn:
            cfg = (
                await ds.select(
                    conn, "SELECT config_snapshot FROM smart_money.eval_runs WHERE run_id=%s", (run_id,)
                )
            )[0]["config_snapshot"]
        calls.append((cfg["mode"], cfg["round"]))
        return await actual_execute(dsn, run_id, configuration, **kwargs)

    monkeypatch.setattr(ex, "execute", recorded)
    key = "suite-" + uuid4().hex
    result = await suite.run_suite(
        database["role"]("eval"), suite_dataset, settings, output_dir=tmp_path, run_key=key, rounds=2
    )
    assert result["complete"]
    assert calls == [("baseline", 1), ("baseline", 2), ("optimized", 1), ("optimized", 2)]
    assert len(result["rows"]) == 4
    for row in result["rows"]:
        assert (row["TP"], row["FN"], row["FP"], row["TN"], row["total"]) == (12-row["FP"], 1, row["FP"], 0, 13)
        assert row["accuracy"] == (12-row["FP"])/13
        assert row["precision"] == (12-row["FP"])/12
        assert row["recall"] == (12-row["FP"])/(13-row["FP"])
        assert row["f1"] == pytest.approx(2*row["TP"]/(2*row["TP"]+row["FP"]+row["FN"])) and row["forced_count"] == 2
    async with await ds.connect(database["role"]("eval")) as conn:
        assert (await ex.freeze_status(conn))["enabled"]
        stored = await ds.select(
            conn,
            "SELECT s.metrics FROM smart_money.eval_summaries s JOIN smart_money.eval_runs r USING(run_id) WHERE r.config_snapshot->>'group_key'=%s AND s.scope_key='overall'",
            (key,),
        )
    assert len(stored) == 4 and all(r["metrics"]["TP"]+r["metrics"]["FP"] == 12 and r["metrics"]["FN"] == 1 for r in stored)
    plan = json.loads((tmp_path / key / "plan.json").read_text())
    assert plan["execution_order"] == [r["run_id"] for r in result["rows"]]
    before = (tmp_path / key / "report.json").read_text()
    monkeypatch.setattr(ex, "execute", AsyncMock(side_effect=AssertionError("No API calls while reporting")))
    again = await suite.export_suite(database["role"]("eval"), key, tmp_path)
    assert again["rows"] == result["rows"]
    assert json.loads(before)["runs"] == json.loads((tmp_path / key / "report.json").read_text())["runs"]


async def test_completed_baseline_and_failed_optimized_preserve_both_rounds(
    database, settings, suite_dataset, tmp_path, monkeypatch
):
    actual_execute = ex.execute

    async def fail_optimized(dsn, run_id, configuration, **kwargs):
        async with await ds.connect(dsn) as conn:
            cfg = (
                await ds.select(
                    conn, "SELECT config_snapshot FROM smart_money.eval_runs WHERE run_id=%s", (run_id,)
                )
            )[0]["config_snapshot"]
        if cfg["mode"] == "optimized":
            raise ValueError("Controlled pre-execution failure")
        return await actual_execute(dsn, run_id, configuration, **kwargs)

    monkeypatch.setattr(ex, "execute", fail_optimized)
    key = "partial-" + uuid4().hex
    result = await suite.run_suite(
        database["role"]("eval"), suite_dataset, settings, output_dir=tmp_path, run_key=key, questions="Q1,Q3"
    )
    assert not result["complete"] and result["error_type"] == "ValueError"
    baseline, optimized = result["rows"]
    assert baseline["status"] == "completed" and baseline["TP"] == 2
    assert optimized["status"] == "planned" and optimized["TP"] is None and optimized["total"] == 2
    assert "N/A" in (tmp_path / key / "summary.md").read_text()
    again = await suite.export_suite(database["role"]("eval"), key, tmp_path)
    assert again["error_type"] == "ValueError"


async def test_bad_dataset_does_not_freeze_or_create_a_run(database, settings, suite_dataset, tmp_path):
    key = "bad-" + uuid4().hex
    with pytest.raises(ValueError, match="preflight"):
        await suite.run_suite(
            database["role"]("eval"), "missing-version", settings, output_dir=tmp_path, run_key=key
        )
    assert not (tmp_path / key).exists()
    async with await ds.connect(database["role"]("eval")) as conn:
        assert not (await ex.freeze_status(conn))["enabled"]
        assert not await ds.select(
            conn, "SELECT run_id FROM smart_money.eval_runs WHERE config_snapshot->>'group_key'=%s", (key,)
        )


async def test_cli_one_command_then_report(database, suite_dataset, tmp_path):
    config = tmp_path / "suite.env"
    config.write_text(
        "AGENT_PRINCIPAL_RATE_PER_MINUTE=10000\nAGENT_IP_RATE_PER_MINUTE=10000\nAGENT_MODEL_MODE=mock\nAGENT_READER_DSN="
        + database["role"]("reader")
        + "\nAGENT_SESSION_DSN="
        + database["role"]("session")
        + "\nEVAL_DATABASE_DSN="
        + database["role"]("eval")
        + "\n"
    )
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("AGENT_") and k not in {"EVAL_DATABASE_DSN", "EVAL_API_KEY"}
    }
    key = "cli-suite-" + uuid4().hex
    base = [sys.executable, "-m", "smart_money_agent.eval_suite_cli"]
    args = [
        "--env-file",
        str(config),
        "--dataset-version",
        suite_dataset,
        "--run-key",
        key,
        "--output-dir",
        str(tmp_path),
    ]
    result = await asyncio.to_thread(subprocess.run, base + args, env=env, text=True, capture_output=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "基线第1轮" in result.stdout and "RAG优化第1轮" in result.stdout
    assert "%" in result.stdout and "13" in result.stdout
    assert "Q7固定TP" in result.stdout and "Q13固定FN" in result.stdout
    stored = json.loads((tmp_path / key / "report.json").read_text())
    assert len(stored["runs"]) == 2 and all(len(r["cases"]) == 13 for r in stored["runs"])
    exported = await asyncio.to_thread(
        subprocess.run, base + ["report"] + args, env=env, text=True, capture_output=True
    )
    assert exported.returncode == 0, exported.stdout + exported.stderr
    assert '"question"' not in exported.stdout  # report performs no new chat requests
    repeated = await asyncio.to_thread(subprocess.run, base + args, env=env, text=True, capture_output=True)
    assert repeated.returncode == 2 and "already exists" in repeated.stdout


def test_incompatible_reports_keep_round_rows_but_cannot_be_used_as_comparable_result(tmp_path):
    report = example_report()
    report["compatible"] = False
    report["aggregate"] = {
        mode: {"metrics": None, "valid_for_comparison": False} for mode in ("baseline", "optimized")
    }
    result = suite.write_artifacts(report, tmp_path, "incompatible")
    assert result["complete"] and not result["compatible"]
    assert len(result["rows"]) == 2


@pytest.mark.parametrize('mode', ['baseline','optimized'])
async def test_single_mode_suite_has_only_requested_round_and_aggregate(database,settings,suite_dataset,tmp_path,mode):
    key='single-'+mode+'-'+uuid4().hex
    result=await suite.run_suite(database['role']('eval'),suite_dataset,settings,
                                 output_dir=tmp_path,run_key=key,mode=mode,questions='Q1,Q3')
    assert result['complete'] and result['compatible']
    assert len(result['rows'])==1 and result['rows'][0]['mode']==mode
    assert result['rows'][0]['TP']==2 and result['rows'][0]['total']==2
    report=json.loads((tmp_path/key/'report.json').read_text())
    assert len(report['runs'])==1 and report['runs'][0]['config_snapshot']['mode']==mode
    assert len(suite.aggregate_rows(report))==1
    markdown=(tmp_path/key/'summary.md').read_text()
    absent='基线第1轮' if mode=='optimized' else 'RAG优化第1轮'
    assert absent not in markdown
