import unittest
from pathlib import Path

from evaluate_trace import evaluate, read_trace, summarize_model_calls


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


class EvaluateTraceTests(unittest.TestCase):
    def test_valid_and_invalid_refund_traces(self):
        self.assertEqual(evaluate(read_trace(EXAMPLES / "refund_review_trace.jsonl")), [])
        failures = evaluate(read_trace(EXAMPLES / "refund_review_trace_invalid.jsonl"))
        self.assertIn("拒绝审批后工单状态错误，应保持 waiting_for_review", failures)

    def test_manual_route_must_not_query_orders(self):
        events = read_trace(EXAMPLES / "manual_review_trace.jsonl")
        self.assertEqual(evaluate(events, "manual-review"), [])
        events.append(dict(events[0], event="order_lookup"))
        self.assertTrue(evaluate(events, "manual-review"))

    def test_missing_order_trace(self):
        events = read_trace(EXAMPLES / "missing_order_trace.jsonl")
        self.assertEqual(evaluate(events, "missing-order"), [])

    def test_successful_routing_with_deferred_draft_fails_task(self):
        details = (
            ("ticket_routed", {"route": "order_issue", "route_source": "model"}),
            ("order_lookup", {"found": True}),
            ("model_call", {"step": "drafting", "duration_ms": 60.0, "total_tokens": None}),
            ("drafting_deferred", {"reason": "drafting_timeout"}),
        )
        events = [dict(run_id="R1", ticket_id="T001", event=name, details=data,
                       status="waiting_for_manual_review") for name, data in details]
        self.assertEqual(
            evaluate(events, "order-routing", require_model=True),
            ["写稿连续超时后转人工，未生成待审批草稿"],
        )
        metrics = summarize_model_calls(events)
        self.assertEqual(metrics["call_count"], 1)
        self.assertIsNone(metrics["total_tokens"])
