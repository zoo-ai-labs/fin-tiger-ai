"""Publish repeat statistics and provision an isolated Langfuse dashboard via its SDK."""

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path

from smart_money_agent.repeat_statistics import repeat_report, score_prefix


def score_events(statistics):
    """Stable per-trace samples plus one summary anchor per question/mode. No double counting."""
    for sample in statistics["samples"]:
        if not sample["executed"] or not sample["trace_id"]:
            continue
        prefix = score_prefix(sample["group_key"], sample["case_id"], sample["mode"])
        values = {
            "success": sample["success"],
            "correct": sample["correct"],
            "result_consistent": sample["result_consistent"],
            "usage_complete": sample["usage_complete"],
            "round": sample["round"],
        }
        if sample["success"]:
            values.update({key: sample[key] for key in ("request_ms", "retrieval_ms", "sql_ms", "llm_ms")})
            if sample["usage_complete"]:
                values.update(
                    {key + "_tokens": sample["tokens"].get(key) for key in ("input", "output", "total")}
                )
        paired = sample.get("paired")
        if paired:
            values["correctness_regression"] = paired["correctness_regression"]
            for metric in ("request_ms", "retrieval_ms", "sql_ms", "total_tokens"):
                values[metric + "_improved"] = paired[metric]["improved"]
                values[metric + "_saved"] = paired[metric]["saved"]
        for name, value in values.items():
            if value is not None:
                yield sample, prefix + "." + name, float(value)
    for qid, question in statistics["questions"].items():
        for mode, summary in question["by_mode"].items():
            candidates = [
                s
                for s in statistics["samples"]
                if s["case_id"] == qid and s["mode"] == mode and s["executed"] and s["trace_id"]
            ]
            if not candidates:
                continue
            anchor = max(candidates, key=lambda s: s["round"])
            prefix = score_prefix(anchor["group_key"], qid, mode) + ".summary."
            flat = {key: value for key, value in summary.items() if isinstance(value, (int, float))}
            for metric in ("request_ms", "retrieval_ms", "sql_ms", "llm_ms"):
                flat.update({metric + "_" + key: value for key, value in summary[metric].items()})
            for metric in ("input", "output", "total"):
                flat.update(
                    {metric + "_tokens_" + key: value for key, value in summary["tokens"][metric].items()}
                )
            if mode == "optimized":
                paired = question["paired"]
                flat.update(
                    {
                        "paired_" + key: paired[key]
                        for key in (
                            "planned",
                            "both_executed",
                            "correctness_regressions",
                            "regression_eligible",
                        )
                    }
                )
                for metric in ("request_ms", "retrieval_ms", "sql_ms", "total_tokens"):
                    flat.update(
                        {"paired_" + metric + "_" + key: value for key, value in paired[metric].items()}
                    )
            for name, value in flat.items():
                if value is not None:
                    yield anchor, prefix + name, float(value)


def publish_scores(client, report, linked):
    from smart_money_agent.langfuse_comparison import score

    stats = repeat_report(report)
    count = 0
    for sample, name, value in score_events(stats):
        key = (sample["round"], sample["case_id"], sample["mode"])
        if key not in linked:
            continue
        # Do not publish a summary for a partly uploaded group as if cloud coverage were complete.
        if ".summary." in name and any(
            s["executed"] and (s["round"], s["case_id"], s["mode"]) not in linked
            for s in stats["samples"]
            if s["case_id"] == sample["case_id"] and s["mode"] == sample["mode"]
        ):
            continue
        score(
            client,
            sample["trace_id"],
            name,
            value,
            timestamp=datetime.fromisoformat(sample["timestamp"]),
            observation_id=sample["observation_id"],
            comment=json.dumps(
                {
                    "statistics_version": stats["version"],
                    "group_key": sample["group_key"],
                    "case_id": sample["case_id"],
                    "rag_mode": sample["mode"],
                    "round": sample["round"],
                    "note": "Within-mode consistency is not correctness; performance wins require two correct successes.",
                },
                ensure_ascii=False,
            ),
        )
        count += 1
    return count


def dashboard_spec(report):
    stats = repeat_report(report)
    groups = {run["config_snapshot"]["group_key"] for run in report["runs"]}
    if (
        len(groups) != 1
        or not stats["questions"]
        or any(not q["compatible"] for q in stats["questions"].values())
    ):
        raise ValueError("CompatibleSingleRepeatGroupRequired")
    group = next(iter(groups))
    identity = hashlib.sha256(group.encode()).hexdigest()[:16]
    specs = []
    for qid, question in stats["questions"].items():

        def widget(title, fields, *, summary=True, trend=False, paired=False):
            modes = ["optimized"] if paired else list(question["by_mode"])
            names = [
                score_prefix(group, qid, mode) + (".summary." if summary else ".") + field
                for mode in modes
                for field in fields
            ]
            if not names:
                return
            specs.append(
                {
                    "name": f"{qid} {title} [{identity}]",
                    "description": f"批次={group}；baseline=基线，optimized=优化。"
                    + (
                        "按执行时间聚合，不保证每个轮次独占时间点；逐轮明细见repeat_samples.csv及Experiments。"
                        if trend
                        else "summary每个问题/模式只有一个锚点评分；比例为0—1；空白表示无有效样本。"
                    ),
                    "view": "scores-numeric",
                    "dimensions": [{"field": "name"}],
                    "metrics": [{"measure": "value", "agg": "avg"}],
                    "filters": [
                        {"column": "name", "operator": "any of", "type": "stringOptions", "value": names}
                    ],
                    "chart_type": "LINE_TIME_SERIES" if trend else "HORIZONTAL_BAR",
                }
            )

        widget("执行次数", ["planned", "executed", "pending", "failed", "correct"])
        widget("正确性与结果稳定性（0—1）", ["correct_rate", "consistency_rate", "failure_rate"])
        widget("数据覆盖率（0—1）", ["execution_coverage", "correctness_coverage", "usage_coverage"])
        widget(
            "耗时中位数及P95（ms）",
            ["request_ms_median", "request_ms_p95", "retrieval_ms_median", "sql_ms_median"],
        )
        widget("平均Token（完整用量）", ["input_tokens_mean", "output_tokens_mean", "total_tokens_mean"])
        widget("请求耗时趋势（ms）", ["request_ms"], summary=False, trend=True)
        widget("检索耗时趋势（ms）", ["retrieval_ms"], summary=False, trend=True)
        widget("总Token趋势（完整用量）", ["total_tokens"], summary=False, trend=True)
        if "optimized" in question["by_mode"] and "baseline" in question["by_mode"]:
            widget(
                "配对提速与Token降低比例（0—1）",
                [
                    "paired_request_ms_improved_rate",
                    "paired_retrieval_ms_improved_rate",
                    "paired_total_tokens_improved_rate",
                ],
                paired=True,
            )
            widget(
                "有效配对数与正确性退化次数",
                [
                    "paired_request_ms_eligible",
                    "paired_total_tokens_eligible",
                    "paired_regression_eligible",
                    "paired_correctness_regressions",
                ],
                paired=True,
            )
    return {
        "name": f"RAG原问题重复测试 · {group}",
        "description": f"smart-money-repeat-v1:{identity}；批次={group}；问题={','.join(stats['questions'])}。"
        "固定输入/快照/模型；文字不评分；缺失不算零；请将时间范围设为测试日期。",
        "widgets": specs,
    }


def _items(api):
    for page in range(1, 101):
        data = api.list(page=page, limit=100).data
        yield from data
        if len(data) < 100:
            return
    raise ValueError("DashboardListingLimitExceeded")


def provision(settings, report, *, client=None):
    """Create/reuse only this batch's managed widgets; read back before reporting success."""
    from smart_money_agent.langfuse_comparison import experiment_client
    from langfuse.api.unstable.dashboard_widgets.types import CreateDashboardWidgetRequest
    from langfuse.api.unstable.dashboards.types import DashboardDefinition

    spec = dashboard_spec(report)
    client = client or experiment_client(settings)
    widgets_api, dashboards_api = client.api.unstable.dashboard_widgets, client.api.unstable.dashboards
    dashboards = [
        d for d in _items(dashboards_api) if d.name == spec["name"] and d.description == spec["description"]
    ]
    if len(dashboards) > 1:
        raise ValueError("DuplicateManagedDashboards")
    dashboard = (
        dashboards[0]
        if dashboards
        else dashboards_api.create(name=spec["name"], description=spec["description"])
    )
    existing = {w.name: w for w in _items(widgets_api)}
    placements = []
    for index, raw in enumerate(spec["widgets"]):
        request = CreateDashboardWidgetRequest.model_validate(raw)
        widget = existing.get(raw["name"])
        if widget is None:
            widget = widgets_api.create(**request.model_dump(exclude_none=True))
        # Version-specific names isolate managed widgets. Do not modify user-created widget definitions.
        read = widgets_api.get(widget.id)
        actual = read.model_dump(exclude_none=True)
        for key, value in request.model_dump(exclude_none=True).items():
            if actual.get(key) != value:
                raise ValueError("DashboardWidgetReadbackMismatch")
        placements.append(
            {
                "type": "widget",
                "id": hashlib.sha256((dashboard.id + widget.id).encode()).hexdigest()[:24],
                "widget_id": widget.id,
                "x": (index % 2) * 6,
                "y": (index // 2) * 6,
                "width": 6,
                "height": 6,
            }
        )
    definition = DashboardDefinition.model_validate({"widgets": placements})
    dashboards_api.update(dashboard.id, definition=definition)
    readback = dashboards_api.get(dashboard.id)
    if readback.definition.model_dump() != definition.model_dump():
        raise ValueError("DashboardReadbackMismatch")
    return {
        "status": "created_or_reused",
        "dashboard_id": dashboard.id,
        "name": spec["name"],
        "widget_count": len(placements),
        "location": "Langfuse project → Dashboards → " + spec["name"],
    }


def main():
    parser = argparse.ArgumentParser(
        description="为已保存的原问题重复报告补传评分并建立Langfuse看板，不调用模型"
    )
    parser.add_argument("--report-file", type=Path, required=True)
    parser.add_argument("--env-file", type=Path, default=Path("smart_money_agent/.env"))
    parser.add_argument("--spec-only", action="store_true", help="仅输出看板定义，不连接数据库或云端")
    args = parser.parse_args()
    try:
        report = json.loads(args.report_file.read_text())
        if args.spec_only:
            result = dashboard_spec(report)
        else:
            from smart_money_agent.langfuse_comparison import publish_report
            from smart_money_agent.settings import Settings

            settings = Settings(_env_file=args.env_file)
            publication = publish_report(settings, report)
            if publication["status"] != "verified":
                print(
                    json.dumps({"status": "incomplete", "langfuse_export": publication}, ensure_ascii=False)
                )
                return 2
            result = provision(settings, report)
            (args.report_file.parent / "langfuse_dashboard.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            # Refresh derived publication state only; preserve every original run/answer/grade.
            report.update(
                langfuse_export=publication,
                langfuse_dashboard=result,
                repeat_statistics=repeat_report(report),
            )
            args.report_file.write_text(
                json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        print(json.dumps({"status": "failed", "error_type": type(exc).__name__}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
