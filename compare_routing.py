import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from evaluate_trace import evaluate, summarize_model_calls


ROOT = Path(__file__).resolve().parent
DEFAULT_DATASET = ROOT / "examples" / "routing_comparison_cases.json"
SCENARIO_ROUTES = {
    "order-routing": "order_issue",
    "missing-order": "order_issue",
    "manual-review": "manual_review",
}


def load_cases(path):
    cases = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(cases, list) or not cases:
        raise ValueError("评测集必须是非空 JSON 数组")

    seen = set()
    for index, case in enumerate(cases, start=1):
        ticket = case.get("ticket") if isinstance(case, dict) else None
        if not isinstance(ticket, dict) or any(
            not isinstance(ticket.get(field), str) or not ticket[field].strip()
            for field in ("ticket_id", "message")
        ):
            raise ValueError(f"第 {index} 条用例缺少有效的 ticket_id 或 message")
        ticket_id = ticket["ticket_id"]
        if ticket_id in seen:
            raise ValueError(f"工单编号重复：{ticket_id}")
        seen.add(ticket_id)

        scenario = case.get("scenario")
        expected = SCENARIO_ROUTES.get(scenario) if isinstance(scenario, str) else None
        if expected is None or case.get("expected_route") != expected:
            raise ValueError(f"{ticket_id} 的场景与标准路由不匹配")

        category = case.get("category")
        if category is not None and (not isinstance(category, str) or not category.strip()):
            raise ValueError(f"{ticket_id} 的 category 必须是非空字符串")

    return cases


def run_workflow(studio, db, *args):
    result = subprocess.run(
        [sys.executable, "-B", str(studio / "review_workflow.py"), "--db", str(db), *args],
        cwd=studio, env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        capture_output=True, encoding="utf-8", timeout=210,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"工作流退出码 {result.returncode}")
    return result.stdout


def run_case(studio, db, mode, case, ticket_path):
    row = {"id": case["ticket"]["ticket_id"], "expected_route": case["expected_route"]}
    if case.get("category") is not None:
        row["category"] = case["category"]
    args = ["start", "--ticket", str(ticket_path)]
    if mode == "model":
        args.append("--model")
    try:
        task = json.loads(run_workflow(studio, db, *args))
        events = [json.loads(line) for line in
                  run_workflow(studio, db, "trace", task["run_id"]).splitlines()]
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        return {**row, "route_correct": False, "workflow_passed": False, "error": str(error)}

    actual_route = next((e["details"].get("route") for e in events
                         if e["event"] == "ticket_routed"), None)
    failures = evaluate(events, case["scenario"], require_model=(mode == "model"))
    route_correct = actual_route == case["expected_route"]
    if not route_correct:
        failures.append("分流与标准答案不一致")
    metrics = summarize_model_calls(events)
    routing = summarize_model_calls([
        e for e in events if e["event"] == "model_call" and e["details"].get("step") == "routing"
    ])
    if mode == "model" and routing is None:
        failures.append("缺少分流模型用量记录")
    return {
        **row,
        "actual_route": actual_route,
        "route_correct": route_correct,
        "workflow_passed": not failures,
        "events": [e["event"] for e in events if e["event"] != "model_call"],
        "failures": failures,
        "routing_model": routing,
        "workflow_model": metrics,
    }


def run_suite(studio, mode, cases):
    if mode == "model":
        try:
            config = subprocess.run(
                [sys.executable, "-B", str(studio / "model_config.py"), "status"],
                cwd=studio, env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                capture_output=True, encoding="utf-8", timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired):
            return {"status": "not_run", "configuration_error": "无法检查工作台的模型配置"}
        if config.returncode:
            return {"status": "not_run",
                    "configuration_error": config.stderr.strip() or "模型配置不可用"}

    with TemporaryDirectory() as temp:
        work = Path(temp)
        db = work / "reviews.sqlite3"
        results = []
        for index, case in enumerate(cases):
            ticket_path = work / f"ticket-{index}.json"
            ticket_path.write_text(json.dumps(case["ticket"], ensure_ascii=False), encoding="utf-8")
            results.append(run_case(studio, db, mode, case, ticket_path))

    by_category = {}
    for row in results:
        if "category" in row:
            counts = by_category.setdefault(row["category"], {
                "case_count": 0, "route_correct": 0, "workflow_passed": 0,
            })
            counts["case_count"] += 1
            counts["route_correct"] += row["route_correct"]
            counts["workflow_passed"] += row["workflow_passed"]

    report = {
        "status": "completed",
        "case_count": len(results),
        "route_correct": sum(row["route_correct"] for row in results),
        "workflow_passed": sum(row["workflow_passed"] for row in results),
        "results": results,
    }
    if by_category:
        report["by_category"] = by_category
    return report


def main():
    parser = argparse.ArgumentParser(description="用同一批工单对比规则分流和模型分流")
    parser.add_argument("--studio", type=Path, default=ROOT.parent / "workflow-agent-studio")
    parser.add_argument("--mode", choices=("rule", "model", "both"), default="both")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET, help="评测用例 JSON 文件")
    parser.add_argument("--case", action="append", default=[], help="只运行指定工单编号，可重复使用")
    parser.add_argument("--output", type=Path, help="另存 JSON 报告")
    args = parser.parse_args()
    studio = args.studio.resolve()
    if not (studio / "review_workflow.py").is_file():
        parser.error("找不到工作台的 review_workflow.py，请用 --studio 指定目录")

    try:
        cases = load_cases(args.dataset)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    if args.case:
        requested = set(args.case)
        unknown = requested - {case["ticket"]["ticket_id"] for case in cases}
        if unknown:
            parser.error("找不到工单：" + "、".join(sorted(unknown)))
        cases = [case for case in cases if case["ticket"]["ticket_id"] in requested]

    modes = ("rule", "model") if args.mode == "both" else (args.mode,)
    report = {mode: run_suite(studio, mode, cases) for mode in modes}
    output = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output is not None:
        args.output.write_text(output + "\n", encoding="utf-8")
    print(output)
    return 2 if any(result["status"] == "not_run" for result in report.values()) else 0


if __name__ == "__main__":
    raise SystemExit(main())
