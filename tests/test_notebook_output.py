"""Notebook output stays concise: tool results and scenario reports are summaries, not raw JSON dumps."""
import json
from datetime import date, timedelta

from langchain_core.messages import AIMessage, ToolMessage

from inventory_agent.agent_app import render_graph_updates, summarize_tool_result
from inventory_agent.stage4 import scenario_report, scenario_summary_rows


def _sales_rows():
    start = date(2025, 12, 1)
    rows = [{"date": (start + timedelta(days=i)).isoformat(), "units": 10, "annotation": None} for i in range(90)]
    rows[75]["annotation"] = "One-off bulk order from a school; not regular demand"
    return rows


def test_sales_history_is_summarized_not_listed():
    content = json.dumps(_sales_rows())
    text = summarize_tool_result("get_sales_history", content)
    assert text.startswith("90 daily rows 2025-12-01…2026-02-28, 900 units")
    assert "annotated: 2026-02-14" in text
    assert len(text) <= 240 and '"units"' not in text


def test_demand_eoq_and_decision_results_show_key_metrics_only():
    demand = {"sku": "PEN-BLU", "window_start": "2025-12-01", "window_end": "2026-02-28", "days": 90, "units": 812,
              "excluded_sales_ids": ["2026-02-14"], "average_daily_demand": "9.02", "annual_demand": "3293.11",
              "simplification": "long text " * 20}
    text = summarize_tool_result("estimate_demand", json.dumps(demand))
    assert text == "812 units over 90 days (2025-12-01…2026-02-28), avg/day 9.02, excluded ['2026-02-14']"

    eoq = {"sku": "PEN-BLU", "demand": demand, "suppliers": [
        {"supplier_code": "DESK", "eoq": "361.2", "candidate_quantities": list(range(40)),
         "candidate_costs": [{"quantity": q, "quote": {"total": "1"}} for q in range(40)]}]}
    text = summarize_tool_result("calculate_eoq", json.dumps(eoq))
    assert "DESK EOQ 361.2" in text and "candidate" not in text and len(text) <= 240

    assert summarize_tool_result("log_decision", "17") == "decision #17 logged"
    assert summarize_tool_result("get_supplier_messages", json.dumps([{"date": "d", "message": "m"}] * 4)) \
        == "4 item(s); fields date, message"


def test_streamed_turn_prints_one_line_per_tool_result(capsys):
    updates = [
        {"agent": {"messages": [AIMessage(content="", tool_calls=[
            {"name": "get_sales_history", "args": {"sku": "PEN-BLU"}, "id": "c1"}])]}},
        {"tools": {"messages": [ToolMessage(content=json.dumps(_sales_rows()), name="get_sales_history", tool_call_id="c1")]}},
        {"tools": {"messages": [ToolMessage(content="Tool error: analysis-only turn", name="create_purchase_order",
                                            tool_call_id="c2", status="error")]}},
    ]
    render_graph_updates(updates)
    out = capsys.readouterr().out
    assert "→ get_sales_history(sku=PEN-BLU)" in out
    assert "← get_sales_history: 90 daily rows" in out
    assert "✗ create_purchase_order: Tool error: analysis-only turn" in out
    assert '"date"' not in out and len(out.splitlines()) <= 4


def _anomaly_result():
    return {
        "scenario": "anomaly", "run_id": "1b4e28ba-2fa1-11d2-883f-0016d3cca427", "thread_id": "inventory-anomaly-1b4e28ba",
        "model_error_type": None,
        "checks": {"annotated_sale_found": True, "agent_calculated_eoq_before": True,
                   "agent_explains_daily_aggregate_simplification": False, "no_orders_created": True,
                   "model_write_tool_calls": [], "observed_order_count": 0},
        "tool_calls": [{"name": "get_sales_history", "args": {}}, {"name": "calculate_eoq", "args": {}},
                       {"name": "log_decision", "args": {}}],
        "tool_results": [{"name": "get_sales_history", "content": "[...]", "status": None},
                         {"name": "log_decision", "content": "17", "status": None}],
        "agent_messages": ["..."], "orders_after_turn": [],
        "observations": {"deterministic_comparison": {
            "annotated_sale_id": "2026-02-14", "annotation": "School bulk order",
            "demand_units": (812, 740), "average_daily_demand": ("9.02", "8.22"),
            "eoq_by_supplier": {"DESK": ("361.2", "344.8")}, "simplification": "..."}},
    }


def test_scenario_report_lists_calls_metrics_and_decision_id():
    report = scenario_report(_anomaly_result())
    assert report.splitlines()[0] == "Scenario anomaly · run 1b4e28ba… · thread inventor…"
    assert "Tool calls (3): get_sales_history → calculate_eoq → log_decision" in report
    assert "Checks: 3/4 passed" in report and "✗ agent_explains_daily_aggregate_simplification" in report
    assert "Demand, 90 days: 812 → 740 units; avg/day 9.02 → 8.22" in report
    assert "EOQ DESK: 361.2 → 344.8" in report
    assert report.endswith("Logged decision ID: 17")
    assert len(report.splitlines()) <= 12


def test_summary_rows_are_one_compact_row_per_scenario():
    assert scenario_summary_rows({"anomaly": _anomaly_result()}) == [
        {"scenario": "anomaly", "checks_passed": "3/4", "tool_calls": 3, "orders": 0, "decision_ids": "17", "model_error": ""}]


def test_notebook_tool_count_assertions_match_the_tool_list():
    """Every tool-count assertion in the generated notebooks must equal the real number of model tools."""
    import json as _json
    import re
    from pathlib import Path

    from inventory_agent.tools import build_model_tools

    from unittest.mock import MagicMock

    expected = len(build_model_tools(MagicMock()))
    root = Path(__file__).parents[1] / "notebooks"
    for name in ("inventory-agent-stage3.ipynb", "inventory-agent-ex6.ipynb"):
        cells = _json.loads((root / name).read_text(encoding="utf-8"))["cells"]
        code = "\n".join("".join(c["source"]) for c in cells if c["cell_type"] == "code")
        counts = re.findall(r'\["tool_count"\] == (\d+)|len\((?:names|tools)\) == (\d+)', code)
        assert counts, name
        assert {int(a or b) for a, b in counts} == {expected}, (name, counts)
