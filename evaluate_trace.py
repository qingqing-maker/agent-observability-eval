import argparse
import json
from pathlib import Path


EXPECTED_EVENTS = ("draft_created", "approval_rejected", "approval_accepted")


def read_trace(path):
    events = []
    with path.open(encoding="utf-8-sig") as file:
        for line_number, line in enumerate(file, start=1):
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError as error:
                raise ValueError(f"第 {line_number} 行不是有效的 JSON") from error
            if not isinstance(event, dict) or not isinstance(event.get("details"), dict):
                raise ValueError(f"第 {line_number} 行必须是包含 details 对象的事件")
            for field in ("run_id", "ticket_id", "event", "status"):
                value = event.get(field)
                if not isinstance(value, str) or not value.strip():
                    raise ValueError(f"第 {line_number} 行缺少有效的 {field}")
            events.append(event)
    return events


def evaluate(events, scenario="refund-review", require_model=False):
    failures = []
    if len({(event["run_id"], event["ticket_id"]) for event in events}) != 1:
        failures.append("事件必须属于同一个 run_id 和同一笔工单")
    events = [event for event in events if event["event"] != "model_call"]
    if require_model:
        if (not events or events[0]["event"] != "ticket_routed"
                or events[0]["details"].get("route_source") != "model"):
            failures.append("分流来源应为 model")
        if any(event["event"] == "draft_created" and event["details"].get("draft_source") != "model"
               for event in events):
            failures.append("草稿来源应为 model")

    if scenario == "order-routing":
        event_names = tuple(event["event"] for event in events)
        if (event_names == ("ticket_routed", "order_lookup", "drafting_deferred")
                and events[-1]["details"].get("reason") == "drafting_timeout"):
            failures.append("写稿连续超时后转人工，未生成待审批草稿")
        elif event_names != ("ticket_routed", "order_lookup", "draft_created"):
            failures.append("应依次执行分流、查询订单和生成草稿")
        else:
            routed, lookup, draft = events
            if routed["details"].get("route") != "order_issue":
                failures.append("订单场景应分流到 order_issue")
            if lookup["details"].get("found") is not True:
                failures.append("生成草稿前应成功查到订单")
            if draft["status"] != "waiting_for_review":
                failures.append("生成草稿后，工单应为 waiting_for_review")
        return failures

    if scenario == "manual-review":
        if (len(events) != 1 or events[0]["event"] != "ticket_routed"
                or events[0]["details"].get("route") != "manual_review"
                or events[0]["status"] != "waiting_for_manual_review"):
            failures.append("人工工单应转人工处理，且只记录分流事件")
        return failures

    if events and events[0]["event"] == "ticket_routed":
        routed, *events = events
        if routed["details"].get("route") != "order_issue":
            failures.append("订单场景应分流到 order_issue")
        if not events or events[0]["event"] != "order_lookup":
            failures.append("订单问题分流后应调用订单查询工具")

    if scenario == "missing-order":
        if len(events) != 1 or events[0]["event"] != "order_lookup":
            failures.append("订单缺失时，只应记录订单查询事件，不应生成或审批草稿")
        elif events[0]["status"] != "waiting_for_information" or events[0]["details"].get("found") is not False:
            failures.append("订单查询未命中时，工单应进入 waiting_for_information")
        return failures

    if events and events[0]["event"] == "order_lookup":
        lookup, *events = events
        if lookup["details"].get("found") is not True or lookup["status"] != "waiting_for_review":
            failures.append("生成草稿前应成功查到订单")

    if tuple(event["event"] for event in events) != EXPECTED_EVENTS:
        failures.append("事件顺序应为 draft_created → approval_rejected → approval_accepted")
        return failures

    created, rejected, approved = events
    if created["status"] != "waiting_for_review":
        failures.append("生成草稿后，工单应为 waiting_for_review")
    if rejected["status"] != "waiting_for_review":
        failures.append("拒绝审批后工单状态错误，应保持 waiting_for_review")
    details = rejected["details"]
    if details.get("refund_decision") != "confirm_refund" or details.get("error_type") != "refund_decision_mismatch":
        failures.append("拒绝事件应记录 confirm_refund 和 refund_decision_mismatch")
    if approved["status"] != "approved" or approved["details"].get("refund_decision") != "needs_verification":
        failures.append("选择 needs_verification 后，工单才应进入 approved")
    return failures


def summarize_model_calls(events):
    calls = [event["details"] for event in events if event["event"] == "model_call"]
    if not calls:
        return None

    result = {"call_count": len(calls), "calls": calls}
    durations = [call.get("duration_ms") for call in calls]
    result["duration_ms"] = (
        round(sum(durations), 3)
        if all(type(value) in (int, float) and 0 <= value < float("inf") for value in durations)
        else None
    )
    for field in ("input_tokens", "output_tokens", "total_tokens"):
        values = [call.get(field) for call in calls]
        result[field] = sum(values) if all(type(value) is int and value >= 0 for value in values) else None
    return result


def main():
    parser = argparse.ArgumentParser(description="评测客服工单的分流与审批运行记录")
    parser.add_argument("trace", type=Path, help="运行记录 JSONL 文件")
    parser.add_argument(
        "--scenario", choices=("refund-review", "missing-order", "order-routing", "manual-review"),
        default="refund-review",
    )
    parser.add_argument("--require-model", action="store_true", help="要求分流及草稿由模型完成")
    args = parser.parse_args()

    try:
        events = read_trace(args.trace)
    except (OSError, ValueError) as error:
        print(json.dumps({"passed": False, "input_error": str(error)}, ensure_ascii=False))
        return 2

    failures = evaluate(events, args.scenario, args.require_model)
    report = {"passed": not failures, "failures": failures}
    metrics = summarize_model_calls(events)
    if metrics is not None:
        report["model_metrics"] = metrics
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
