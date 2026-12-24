"""Repeated original-question measurements. No model calls, gold edits or forced labels."""

from collections import defaultdict
import hashlib
import json
import math
from statistics import mean, median, pstdev

from smart_money_agent.rag_comparison import SCENARIOS, projection

VERSION = "original-question-repeat-v1"
MODES = ("baseline", "optimized")


def score_prefix(group, question, mode):
    # A bounded, batch-specific namespace also works on older traces without metadata filters.
    digest = hashlib.sha256(group.encode()).hexdigest()[:16]
    return f"repeat.{digest}.{question}.{mode}"


def number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


def distribution(values):
    values = sorted(v for value in values if (v := number(value)) is not None)
    return {
        "count": len(values),
        "mean": mean(values) if values else None,
        "median": median(values) if values else None,
        # Nearest-rank, explicitly not the ClickHouse/dashboard percentile implementation.
        "p95": values[math.ceil(0.95 * len(values)) - 1] if values else None,
        "min": min(values) if values else None,
        "max": max(values) if values else None,
        "stddev": pstdev(values) if values else None,
    }


def rate(numerator, denominator):
    return numerator / denominator if denominator else None


def equivalent(a, b):
    from smart_money_agent.experiment_cli import compare

    return not compare(a, b) and not compare(b, a)


def observations(report):
    """Keep pending cases as denominator rows; never match questions by list position."""
    rows = []
    for run in report["runs"]:
        cfg = run["config_snapshot"]
        manifest = {row["case_id"]: row for row in run.get("dataset_manifest", [])}
        cases = {case["case_id"]: case for case in run.get("cases", [])}
        for qid in sorted(manifest, key=lambda key: int(key[1:])):
            source = manifest[qid]
            if source["scenario"] not in SCENARIOS:
                continue
            case = cases.get(qid, {})
            evaluation = case.get("evaluation") or {}
            monitoring = evaluation.get("monitoring") or {}
            body = case.get("model_output") or {}
            executed = evaluation.get("executed") is True
            http = evaluation.get("http_status", monitoring.get("http_status", 0)) or 0
            success = (
                executed
                and 200 <= http < 300
                and body.get("status") in {"ok", "no_data"}
                and not evaluation.get("error_type")
            )
            observed = evaluation.get("observed_category")
            correct = observed in {"TP", "TN"} if executed and observed in {"TP", "TN", "FP", "FN"} else None
            settings = {
                k: v
                for k, v in cfg.get("settings", {}).items()
                if k not in {"rag_mode", "rag_optimization_enabled"}
            }
            signature = json.dumps(
                [
                    run.get("dataset_hash"),
                    run.get("batch_id"),
                    source,
                    settings,
                    cfg.get("transport"),
                    cfg.get("policy"),
                ],
                sort_keys=True,
                default=str,
            )
            rows.append(
                {
                    "case_id": qid,
                    "mode": cfg["mode"],
                    "round": cfg["round"],
                    "group_key": cfg["group_key"],
                    "run_key": run["run_key"],
                    "run_status": run["status"],
                    "signature": hashlib.sha256(signature.encode()).hexdigest(),
                    "executed": executed,
                    "success": success,
                    "correct": correct,
                    "projection": projection(body) if success else None,
                    "usage_complete": monitoring.get("usage_complete") is True,
                    "tokens": monitoring.get("tokens") or {},
                    **{
                        key: number(monitoring.get(key))
                        for key in ("request_ms", "retrieval_ms", "sql_ms", "llm_ms", "retry_attempts")
                    },
                    "trace_id": monitoring.get("trace_id"),
                    "observation_id": monitoring.get("observation_id"),
                    "timestamp": monitoring.get("started_at") or run.get("created_at"),
                    "question": source.get("test_case", {}).get("turns", [{}])[0].get("message"),
                }
            )
    return rows


def repeat_report(report):
    """Summarize within-mode repeatability separately from paired quality/performance."""
    rows = observations(report)
    questions, all_samples = {}, []
    for qid in sorted({row["case_id"] for row in rows}, key=lambda key: int(key[1:])):
        selected = sorted(
            (row for row in rows if row["case_id"] == qid), key=lambda row: (row["round"], row["mode"])
        )
        keys = [(r["mode"], r["round"]) for r in selected]
        compatible = (
            report.get("compatible", False)
            and len({r["signature"] for r in selected}) == 1
            and len(keys) == len(set(keys))
            and len({r["group_key"] for r in selected}) == 1
        )
        question = {"question": selected[0]["question"], "compatible": compatible, "by_mode": {}}
        if not compatible:
            question["reason"] = "Incompatible input/snapshot/configuration or duplicate mode/round"
            questions[qid] = question
            continue
        for mode in MODES:
            values = [r for r in selected if r["mode"] == mode]
            if not values:
                continue
            clusters = []
            for row in values:
                if row["projection"] is None:
                    continue
                cluster = next(
                    (c for c in clusters if equivalent(c[0]["projection"], row["projection"])), None
                )
                if cluster is None:
                    clusters.append([row])
                else:
                    cluster.append(row)
            modal = max(clusters, key=len)[0] if clusters else None
            repeated = len(values) >= 2
            for row in values:
                row["result_consistent"] = (
                    bool(
                        row["projection"] is not None
                        and modal
                        and equivalent(row["projection"], modal["projection"])
                    )
                    if repeated and row["executed"]
                    else None
                )
            succeeded = [r for r in values if r["success"]]
            executed = sum(r["executed"] for r in values)
            known = sum(r["correct"] is not None for r in values)
            correct = sum(r["correct"] is True for r in values)
            complete_usage = sum(r["usage_complete"] for r in values if r["executed"])
            summary = {
                "planned": len(values),
                "executed": executed,
                "pending": len(values) - executed,
                "successful": len(succeeded),
                "failed": executed - len(succeeded),
                "correct": correct,
                "correctness_known": known,
                "correctness_unknown": len(values) - known,
                "correct_rate": rate(correct, len(values)) if known else None,
                "correctness_coverage": rate(known, len(values)),
                "failure_rate": rate(executed - len(succeeded), executed),
                "execution_coverage": rate(executed, len(values)),
                "usage_complete_count": complete_usage,
                "usage_coverage": rate(complete_usage, executed),
                "consistency_rate": rate(sum(r["result_consistent"] is True for r in values), len(values))
                if repeated
                else None,
                "modal_trace_id": modal["trace_id"] if modal else None,
                "valid_for_comparison": all(r["run_status"] == "completed" for r in values)
                and executed == len(values),
                **{
                    key: distribution(r[key] for r in succeeded)
                    for key in ("request_ms", "retrieval_ms", "sql_ms", "llm_ms", "retry_attempts")
                },
                "tokens": {
                    key: distribution(r["tokens"].get(key) for r in succeeded if r["usage_complete"])
                    for key in ("input", "output", "total")
                },
            }
            question["by_mode"][mode] = summary
        slots = defaultdict(dict)
        for row in selected:
            slots[row["round"]][row["mode"]] = row
        pairs = []
        for number_, modes in sorted(slots.items()):
            base, opt = modes.get("baseline"), modes.get("optimized")
            pair = {
                "round": number_,
                "both_executed": bool(base and opt and base["executed"] and opt["executed"]),
            }
            eligible = bool(
                base
                and opt
                and base["success"]
                and opt["success"]
                and base["correct"] is True
                and opt["correct"] is True
            )
            pair["correctness_regression"] = (
                not opt["correct"]
                if base and opt and base["correct"] is True and opt["correct"] is not None
                else None
            )
            pair["structured_equal"] = (
                equivalent(base["projection"], opt["projection"])
                if base and opt and base["projection"] is not None and opt["projection"] is not None
                else None
            )
            for metric in ("request_ms", "retrieval_ms", "sql_ms", "total_tokens"):
                a = (
                    number(base["tokens"].get("total"))
                    if base and metric == "total_tokens"
                    else base.get(metric)
                    if base
                    else None
                )
                b = (
                    number(opt["tokens"].get("total"))
                    if opt and metric == "total_tokens"
                    else opt.get(metric)
                    if opt
                    else None
                )
                available = eligible and a is not None and b is not None
                if metric == "total_tokens":
                    available = available and base["usage_complete"] and opt["usage_complete"]
                pair[metric] = {
                    "eligible": bool(available),
                    "saved": a - b if available else None,
                    "saved_ratio": (a - b) / a if available and a else None,
                    "improved": b < a if available else None,
                }
            if opt:
                opt["paired"] = pair
            pairs.append(pair)
        question["paired"] = {
            "planned": len(slots),
            "both_executed": sum(p["both_executed"] for p in pairs),
            "correctness_regressions": sum(p["correctness_regression"] is True for p in pairs),
            "regression_eligible": sum(p["correctness_regression"] is not None for p in pairs),
            **{
                key: {
                    "eligible": sum(p[key]["eligible"] for p in pairs),
                    "improved": sum(p[key]["improved"] is True for p in pairs),
                    "improved_rate": rate(
                        sum(p[key]["improved"] is True for p in pairs), sum(p[key]["eligible"] for p in pairs)
                    ),
                    "mean_saved": mean(v)
                    if (v := [p[key]["saved"] for p in pairs if p[key]["eligible"]])
                    else None,
                }
                for key in ("request_ms", "retrieval_ms", "sql_ms", "total_tokens")
            },
            "rounds": pairs,
        }
        questions[qid] = question
        all_samples.extend(selected)
    return {
        "version": VERSION,
        "questions": questions,
        "samples": all_samples,
        "notes": [
            "Correctness uses observed_category, never forced business labels; prose is excluded.",
            "Consistency is agreement with the modal valid structured result within each mode, not correctness.",
            "Rates retain planned denominators and show coverage. Unknown usage is never zero.",
            "Performance/token wins require both requests successful and correct; ties are not wins.",
            "Latency distributions use successful requests; P95 is nearest-rank and small samples are exploratory.",
        ],
    }


def markdown(statistics):
    def cell(value, *, percent=False):
        return "N/A" if value is None else f"{value:.2%}" if percent else f"{value:.2f}"

    lines = [
        "## 原问题跨轮稳定性（实际正确性，不使用强制标签）",
        "",
        "| 问题 | 模式 | 已执行/计划 | 正确率 | 结果一致率 | 失败率 | 耗时中位数ms | 检索中位数ms | 平均总Token | 用量覆盖率 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    pair_lines = []
    for qid, question in statistics["questions"].items():
        if not question["compatible"]:
            lines.append(f"| {qid} | incompatible | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A |")
        for mode, s in question["by_mode"].items():
            values = [
                qid,
                mode,
                f"{s['executed']}/{s['planned']}",
                cell(s["correct_rate"], percent=True),
                cell(s["consistency_rate"], percent=True),
                cell(s["failure_rate"], percent=True),
                cell(s["request_ms"]["median"]),
                cell(s["retrieval_ms"]["median"]),
                cell(s["tokens"]["total"]["mean"]),
                cell(s["usage_coverage"], percent=True),
            ]
            lines.append("| " + " | ".join(values) + " |")
        pairs = question.get("paired", {})
        if pairs:
            pair_lines.extend(
                [
                    "",
                    f"{qid}：正确性退化 {pairs['correctness_regressions']}/{pairs['regression_eligible']}；"
                    f"总耗时提速配对 {pairs['request_ms']['improved']}/{pairs['request_ms']['eligible']}；"
                    f"Token降低配对 {pairs['total_tokens']['improved']}/{pairs['total_tokens']['eligible']}。",
                    "",
                ]
            )
    lines.extend(pair_lines)
    lines.extend(
        [
            "",
            "单次执行不报告跨轮一致率；缺失用量为N/A；未执行保留分母；性能收益仅比较双方成功且正确的配对。",
            "文字仍需另审；重复次数少时，P95和提升比例仅作探索性参考。",
        ]
    )
    return "\n".join(lines)
