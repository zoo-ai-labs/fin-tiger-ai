"""原问题重复测试：交替执行基线/优化、跨轮统计，并建立Langfuse看板。"""

import argparse
import asyncio
import json
from pathlib import Path

from smart_money_agent import dataset_cli as ds, eval_suite_cli as suite
from smart_money_agent.settings import Settings

RAG_QUESTIONS = {"Q4", "Q5", "Q6", "Q8", "Q9", "Q10"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", nargs="?", choices=["run", "report"], default="run")
    parser.add_argument("--dataset-version", help="冻结的试卷版本，run必填；不自动重建标准答案")
    parser.add_argument("--questions", default="Q10", help="原试卷题号，例如Q10或Q8,Q9,Q10")
    parser.add_argument("--repeats", type=int, default=10, help="每种模式重复次数，2..100")
    parser.add_argument("--mode", choices=["baseline", "optimized", "both"], default="both")
    parser.add_argument("--run-key", help="省略时自动生成唯一批次；report必填")
    parser.add_argument("--env-file", type=Path, default=Path("smart_money_agent/.env"))
    parser.add_argument("--output-dir", type=Path, default=Path("reports/evaluations"))
    parser.add_argument("--no-dashboard", action="store_true", help="仅统计/上传实验，不自动创建看板")
    args = parser.parse_args()

    async def run():
        if args.action == "report":
            if not args.run_key:
                raise ValueError("report requires --run-key")
            return await suite.export_suite(ds.resolve_dsn(args.env_file), args.run_key, args.output_dir)
        if not args.dataset_version:
            raise ValueError("run requires --dataset-version")
        if not 2 <= args.repeats <= 100:
            raise ValueError("repeats must be in 2..100 per mode")
        ids = suite.experiments.question_ids(args.questions)
        if not set(ids) <= RAG_QUESTIONS:
            raise ValueError("Repeat RAG dashboard supports Q4,Q5,Q6,Q8,Q9,Q10")
        settings = Settings(_env_file=args.env_file)
        return await suite.run_suite(
            ds.resolve_dsn(args.env_file),
            args.dataset_version,
            settings,
            output_dir=args.output_dir,
            run_key=args.run_key,
            rounds=args.repeats,
            questions=args.questions,
            mode=args.mode,
            execution_order="alternating",
            dashboard=not args.no_dashboard,
        )

    try:
        result = asyncio.run(run())
        suite.display(result)
        exported = result.get("langfuse_export", {}).get("status", "disabled")
        dashboard = (result.get("langfuse_dashboard") or {}).get("status")
        return (
            0
            if result["complete"]
            and result["compatible"]
            and exported in {"verified", "disabled", "not_applicable"}
            and dashboard in {None, "created_or_reused"}
            else 2
        )
    except Exception as exc:
        print(
            json.dumps(
                {
                    "error": type(exc).__name__,
                    "message": str(exc)
                    if type(exc) is ValueError
                    else "Operation failed; check configuration, connectivity and report path. Secrets omitted.",
                },
                ensure_ascii=False,
            )
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
