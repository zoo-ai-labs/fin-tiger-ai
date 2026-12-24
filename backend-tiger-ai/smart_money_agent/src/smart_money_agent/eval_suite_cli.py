"""One-command evaluation: all baseline rounds, then optimized rounds, then round tables."""

import argparse
import asyncio
import csv
from datetime import datetime
import json
from pathlib import Path
import re
from uuid import uuid4
from zoneinfo import ZoneInfo

import psycopg

from smart_money_agent import dataset_cli as ds
from smart_money_agent import experiment_cli as experiments
from smart_money_agent.settings import Settings
from smart_money_agent.rag_comparison import paired_report
from smart_money_agent.langfuse_comparison import publish_report
from smart_money_agent.repeat_statistics import repeat_report, markdown as repeat_markdown

MODE_NAMES = {"baseline": "基线", "optimized": "RAG优化"}
CSV_FIELDS = (
    "round_name",
    "mode",
    "round",
    "run_key",
    "run_id",
    "status",
    "total",
    "executed_count",
    "TP",
    "FN",
    "FP",
    "TN",
    "accuracy",
    "precision",
    "recall",
    "f1",
    "forced_count",
)
TABLE_FIELDS = (
    "round_name",
    "status",
    "total",
    "TP",
    "FN",
    "FP",
    "TN",
    "accuracy",
    "precision",
    "recall",
    "f1",
)
TABLE_HEADINGS = ("轮次名称", "状态", "题数", "TP", "FN", "FP", "TN", "Accuracy", "Precision", "Recall", "F1")
POLICY_NOTE = "评分口径：Q7固定TP、Q13固定FN；保留实际分类与forced标记。这是项目业务计数，文字尚需另审。"


def new_run_key():
    stamp = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d-%H%M%S")
    return f"suite-{stamp}-{uuid4().hex[:8]}"


def check_run_key(key):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", key):
        raise ValueError(
            "run-key must contain 1..100 letters/digits/dots/underscores/hyphens and start with a letter/digit"
        )
    return key


def round_rows(report):
    rows = []
    for run in report["runs"]:
        config = run["config_snapshot"]
        mode, number = config["mode"], config["round"]
        metrics = next((s["metrics"] for s in run["summaries"] if s["scope_key"] == "overall"), None)
        row = {field: metrics.get(field) if metrics else None for field in CSV_FIELDS}
        row.update(
            round_name=f"{MODE_NAMES[mode]}第{number}轮",
            mode=mode,
            round=number,
            run_key=run["run_key"],
            run_id=run["run_id"],
            status=run["status"],
            total=metrics["total"] if metrics else len(config["questions"]),
        )
        rows.append(row)
    return sorted(rows, key=lambda r: (r["mode"] != "baseline", r["round"], r["run_key"]))


def table(rows):
    def cell(row, field):
        value = row.get(field)
        if value is None:
            return "N/A"
        if field in {"accuracy", "precision", "recall", "f1"}:
            return f"{float(value):.2%}"
        return str(value).replace("|", "\\|").replace("\n", " ")

    lines = ["| " + " | ".join(TABLE_HEADINGS) + " |", "| " + " | ".join("---" for _ in TABLE_FIELDS) + " |"]
    lines.extend("| " + " | ".join(cell(row, key) for key in TABLE_FIELDS) + " |" for row in rows)
    return "\n".join(lines)


def aggregate_rows(report):
    rows = []
    selected_modes = {run["config_snapshot"]["mode"] for run in report["runs"]}
    for mode in ("baseline", "optimized"):
        if selected_modes and mode not in selected_modes:
            continue
        aggregate = report["aggregate"].get(mode, {})
        metrics = aggregate.get("metrics") or {}
        rows.append(
            {
                **metrics,
                "round_name": MODE_NAMES[mode] + "跨轮汇总",
                "status": "completed" if aggregate.get("valid_for_comparison") else "incomplete",
            }
        )
    return rows


def write_artifacts(report, output_dir, run_key, *, error_type=None):
    directory = Path(output_dir) / check_run_key(run_key)
    directory.mkdir(parents=True, exist_ok=True)
    rows = round_rows(report)
    complete = bool(report["runs"]) and all(r["status"] == "completed" for r in report["runs"])
    stability = repeat_report(report)
    report = {
        **report,
        "rag_comparison": paired_report(report),
        "repeat_statistics": stability,
        "suite": {
            **report.get("suite", {}),
            "group_key": run_key,
            "display_order": report.get("suite", {}).get("display_order", "all_baseline_then_all_optimized"),
            "complete": complete,
            "error_type": error_type,
        },
    }
    (directory / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8"
    )
    with (directory / "rounds.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    (directory / "repeat_statistics.json").write_text(
        json.dumps(stability, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8"
    )
    sample_fields = ("case_id", "mode", "round", "run_key", "executed", "success", "correct",
                     "result_consistent", "request_ms", "retrieval_ms", "sql_ms", "llm_ms",
                     "usage_complete", "input_tokens", "output_tokens", "total_tokens", "trace_id")
    with (directory / "repeat_samples.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=sample_fields)
        writer.writeheader()
        for sample in stability["samples"]:
            row = {field: sample.get(field) for field in sample_fields}
            row.update({key + "_tokens": sample["tokens"].get(key) if sample["usage_complete"] else None
                        for key in ("input", "output", "total")})
            writer.writerow(row)
    policy_note = POLICY_NOTE
    if report.get("policy") == "ten-question-business-count-v1":
        policy_note = "历史十题评分口径：Q7固定TP、Q10固定FN；保留原有forced/observed，不按十三题规则重算。"
    markdown = (
        f"# 评测组 {run_key}\n\n完成状态：{'completed' if complete else 'incomplete'}；配置兼容：{report['compatible']}。\n\n"
        f"{policy_note}\n\n## 每轮指标\n\n{table(rows)}\n\n"
        f"## 按模式跨轮汇总\n\n{table(aggregate_rows(report))}\n\n"
        "百分比仅为展示；CSV/JSON保存0—1原始比例。N/A表示尚无汇总或分母为0，不能当作0%或100%。\n\n"
        "完成不代表每题正确；中断/未执行轮保留状态，不作为完整对照。实际逐题差异及forced/observed分类见report.json。\n"
        f"\n{repeat_markdown(stability)}\n"
    )
    if error_type:
        markdown += f"\n执行中止类型：{error_type}。修复后使用新的run-key；当前报告保留已完成和未执行轮次。\n"
    (directory / "summary.md").write_text(markdown, encoding="utf-8")
    return {
        "directory": str(directory),
        "rows": rows,
        "complete": complete,
        "compatible": report["compatible"],
        "error_type": error_type,
        "repeat_statistics": stability,
        "langfuse_dashboard": report.get("langfuse_dashboard"),
        "langfuse_export": report.get("langfuse_export") or {"status": "disabled"},
    }


async def prepare(dsn, version, settings):
    validation = await ds.validate(
        dsn, version, require_fresh=settings.snapshot_freshness_check_enabled,
        max_age_hours=settings.data_max_age_hours
    )
    if not validation["automatic_valid"]:
        failed = ",".join(c["name"] for c in validation["checks"] if not c["passed"])
        raise ValueError(
            "Dataset preflight failed: "
            + failed
            + ". Refresh the source and build a new dataset version if stale; do not overwrite gold answers."
        )
    async with await ds.connect(dsn) as conn:
        frozen = await experiments.freeze_status(conn)
    if not frozen["enabled"]:
        frozen = await experiments.freeze(dsn)
    await experiments.preflight(dsn, version, settings)
    return frozen


async def run_suite(
    dsn, version, settings, *, output_dir, run_key=None, rounds=1, questions="all", mode="both", model=None,
    execution_order="grouped", dashboard=False,
):
    key = check_run_key(run_key or new_run_key())
    if not 1 <= rounds <= 100:
        raise ValueError("rounds must be in 1..100 per mode")
    if mode not in {"baseline", "optimized", "both"}:
        raise ValueError("mode must be baseline, optimized or both")
    if execution_order not in {"grouped", "alternating"}:
        raise ValueError("execution-order must be grouped or alternating")
    if dashboard and not settings.langfuse_experiments_enabled:
        raise ValueError("Dashboard requires enabled Langfuse experiments and content capture")
    experiments.question_ids(questions)
    # Refuse an existing output directory before freezing or creating any new database run.
    directory = Path(output_dir) / key
    if directory.exists():
        raise ValueError("Output group already exists; use a new run-key or use report to re-export")
    frozen = await prepare(dsn, version, settings)
    planned = await experiments.plan(
        dsn,
        version,
        settings,
        run_key=key,
        mode=mode,
        rounds=rounds,
        questions=questions,
        transport="in-process",
    )
    directory.mkdir(parents=True, exist_ok=False)
    ordered = sorted(planned["runs"], key=lambda r: (
        (r["round"], r["mode"] != "baseline") if execution_order == "alternating"
        else (r["mode"] != "baseline", r["round"])
    ))
    planned["execution_order"] = [run["run_id"] for run in ordered]
    planned["execution_order_policy"] = execution_order
    (directory / "plan.json").write_text(
        json.dumps(planned, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"实验组：{key}；模型模式：{settings.model_mode}；冻结批次：{frozen['batch_id']}", flush=True)
    print(f"试卷版本：{version}；评测模式：{mode}；题目：{questions}", flush=True)
    error = None
    # plan() retains paired IDs irrespective of grouped/alternating execution.
    try:
        for run in ordered:
            print(f"开始：{MODE_NAMES[run['mode']]}第{run['round']}轮（{run['run_key']}）", flush=True)
            await experiments.execute(dsn, run["run_id"], settings, model=model)
    except (Exception, asyncio.CancelledError) as exc:
        # Keep actual outputs and pending rows visible instead of omitting the failed stage.
        error = exc
    report = await experiments.report(dsn, group_key=key)
    report["suite"] = {"display_order": "alternating" if execution_order == "alternating" else "all_baseline_then_all_optimized"}
    # Publish only after measurement and persistence; export time is never counted as API latency.
    report["langfuse_export"] = await asyncio.to_thread(publish_report, settings, report)
    if dashboard:
        if report["langfuse_export"]["status"] == "verified":
            from smart_money_agent.repeat_dashboard import provision

            try:
                report["langfuse_dashboard"] = await asyncio.to_thread(provision, settings, report)
            except Exception as exc:
                report["langfuse_dashboard"] = {"status": "failed", "error_type": type(exc).__name__}
        else:
            report["langfuse_dashboard"] = {"status": "not_created", "reason": "ExperimentExportNotVerified"}
    result = write_artifacts(report, output_dir, key, error_type=type(error).__name__ if error else None)
    result["langfuse_export"] = report["langfuse_export"]
    if report.get("langfuse_dashboard"):
        (directory / "langfuse_dashboard.json").write_text(
            json.dumps(report["langfuse_dashboard"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if error:
        print(f"执行未全部完成：{type(error).__name__}；可使用report命令重新导出已落库记录。", flush=True)
    return result


async def export_suite(dsn, run_key, output_dir):
    key = check_run_key(run_key)
    report = await experiments.report(dsn, group_key=key)
    error_type = None
    previous = Path(output_dir) / key / "report.json"
    if previous.exists():
        try:
            saved = json.loads(previous.read_text(encoding="utf-8"))
            publication = saved.get("langfuse_export")
            if publication:
                report["langfuse_export"] = publication
            for field in ("suite", "langfuse_dashboard"):
                if saved.get(field):
                    report[field] = saved[field]
        except (ValueError, OSError):
            pass
    if previous.exists() and any(r["status"] != "completed" for r in report["runs"]):
        try:
            old = json.loads(previous.read_text(encoding="utf-8")).get("suite", {})
            if old.get("group_key") == key:
                error_type = old.get("error_type")
        except (ValueError, OSError):
            pass  # The database is authoritative; a damaged export must not prevent regeneration.
    return write_artifacts(report, output_dir, key, error_type=error_type)


def display(result):
    print("\n每轮评测汇总（Accuracy/Precision/Recall/F1以百分比显示）\n")
    print(table(result["rows"]))
    print("\n" + repeat_markdown(result["repeat_statistics"]))
    print("\n" + POLICY_NOTE)
    print("报告目录：" + result["directory"])
    if result.get("langfuse_export"):
        print("Langfuse实验上报：" + json.dumps(result["langfuse_export"], ensure_ascii=False))
    if result.get("langfuse_dashboard"):
        print("Langfuse看板：" + json.dumps(result["langfuse_dashboard"], ensure_ascii=False))
    print("文件：summary.md（汇总表）、rounds.csv（逐轮原始指标）、report.json（完整报告）")
    print("重复测试：repeat_statistics.json（跨轮统计）、repeat_samples.csv（逐次测量）")
    if (Path(result["directory"]) / "plan.json").exists():
        print("初始计划：plan.json")
    print("数据保持冻结；所有成员完成本批次对比后，可使用experiment_cli unfreeze恢复发布。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", nargs="?", choices=["run", "report"], default="run")
    parser.add_argument("--env-file", type=Path, default=Path("smart_money_agent/.env"))
    parser.add_argument("--dataset-version", default="smart-money-thirteen-q-v2")
    parser.add_argument("--mode", choices=["baseline", "optimized", "both"], default="both",
                        help="run only baseline/optimized, or both (default)")
    parser.add_argument(
        "--run-key", help="optional unique group; auto-generates a Shanghai timestamp + random suffix"
    )
    parser.add_argument(
        "--rounds", type=int, default=1, help="1..100 rounds per mode; executes all baseline rounds first"
    )
    parser.add_argument("--questions", default="all", help="all or selected IDs such as Q1,Q4")
    parser.add_argument("--execution-order", choices=["grouped", "alternating"], default="grouped")
    parser.add_argument("--dashboard", action="store_true", help="上传统计后创建/复用本批次Langfuse看板")
    parser.add_argument("--output-dir", type=Path, default=Path("reports/evaluations"))
    args = parser.parse_args()

    async def run():
        dsn = ds.resolve_dsn(args.env_file)
        if args.action == "report":
            if not args.run_key:
                raise ValueError("report requires --run-key")
            return await export_suite(dsn, args.run_key, args.output_dir)
        settings = Settings(_env_file=args.env_file)
        return await run_suite(
            dsn,
            args.dataset_version,
            settings,
            output_dir=args.output_dir,
            run_key=args.run_key,
            rounds=args.rounds,
            questions=args.questions,
            mode=args.mode,
            execution_order=args.execution_order,
            dashboard=args.dashboard,
        )

    try:
        result = asyncio.run(run())
        display(result)
        exported = result.get("langfuse_export", {}).get("status", "disabled")
        dashboard_ok = (result.get("langfuse_dashboard") or {}).get("status") in {None, "created_or_reused"}
        return 0 if result["complete"] and result["compatible"] and dashboard_ok and exported in {"disabled", "verified", "not_applicable"} else 2
    except (ValueError, psycopg.Error, OSError) as exc:
        # Pydantic validation errors can contain secret input fields; only plain ValueError is printed.
        message = (
            str(exc)
            if type(exc) is ValueError
            else "Operation failed; check setup, connectivity, permissions and writable report path. Secrets are omitted."
        )
        print(json.dumps({"error": type(exc).__name__, "message": message}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
