"""Exercise 6, Task 4: a sent order counts toward stock only from the day it arrives.

reorder_point and plan_orders used to add every sent order to stock on hand whatever its arrival
date. These tests pin the DONE WHEN checks on seed-faithful paper data (tests/task4_fixtures.py):
paper sells 20 reams a day, holds 40 safety stock, North sells it at $5.00 with a 2-day lead and
West at $5.60 with a 3-day lead; today is March 1 and the deadline is March 15.

The PostgreSQL tests at the end run the same checks through the real RPCs, only with an explicit,
disposable TEST_DATABASE_URL.
"""
from __future__ import annotations

import json
import os
from decimal import Decimal
from urllib.parse import urlparse

import pytest

from inventory_agent.agent_app import SYSTEM_INSTRUCTIONS, summarize_tool_result
from inventory_agent.service import InventoryService
from task4_fixtures import FakeClient, paper_state, sent_paper_order

PAPER = "PAPER-LETTER"


def service(state, orders=()):
    return InventoryService(FakeClient(state, list(orders)))


def shortfall_warnings(plan):
    return [w for w in plan.get("warnings", []) if "covers less than" in w]


# --- DONE WHEN 1: reorder_point --------------------------------------------------------------

def test_reorder_point_ignores_a_sent_order_that_arrives_after_the_shelf_is_empty():
    # 80 reams on hand, 200 more due March 12. Paper runs out on March 5.
    api = service(paper_state(on_hand=80, on_order=200), [sent_paper_order("2026-03-12")])
    assert api.predict_stockout(PAPER)["stockout_date"] == "2026-03-05"
    result = api.reorder_point(PAPER, "WEST")
    assert result["lead_time_days"] == 3
    assert result["reorder_point"] == "100.00"  # 20/day * 3 days + 40 safety stock
    assert result["inventory_position"] == 80  # was 280: on hand + every sent order
    assert result["reorder_needed"] is True  # was False
    assert result["on_order_after_window"] == [{"due_on": "2026-03-12", "quantity": 200}]


def test_reorder_point_still_counts_a_sent_order_arriving_inside_the_lead_time_window():
    api = service(paper_state(on_hand=80, on_order=200), [sent_paper_order("2026-03-02")])
    result = api.reorder_point(PAPER, "WEST")
    assert result["inventory_position"] == 280 and result["on_order_in_window"] == 200
    assert result["reorder_needed"] is False


def test_reorder_point_flags_a_gap_before_a_receipt_inside_the_window():
    # 10 reams cannot cover March 1; the 500 reams arriving March 3 come too late for it.
    api = service(paper_state(on_hand=10, on_order=500), [sent_paper_order("2026-03-03", 500)])
    result = api.reorder_point(PAPER, "WEST")
    assert result["inventory_position"] == 510
    assert result["stockout_in_window"] == "2026-03-01"
    assert result["reorder_needed"] is True and "before the sent orders" in result["note"]


def test_reorder_point_unchanged_with_nothing_on_order():
    result = service(paper_state()).reorder_point(PAPER, "WEST")
    assert (result["inventory_position"], result["reorder_point"], result["reorder_needed"]) == (160, "100.00", False)


# --- DONE WHEN 2: plan_orders warns when its quantity covers less than the deadline needs ---------

def test_plan_warns_when_budget_limits_cover_before_a_late_sent_order():
    # 160 reams, 200 due March 12, $300 left. Before: 1 ream, no warning.
    plan = service(paper_state(budget="300.00", on_order=200), [sent_paper_order("2026-03-12")]).plan_orders()
    line = plan["orders"][0]["lines"][0]
    assert plan["orders"][0]["supplier_code"] == "NORTH"
    # North arrives March 3; safety stock must hold through March 11, the day before the receipt.
    assert line["needed_quantity"] == 100 and line["quantity"] == 60
    assert Decimal(plan["total"]) <= Decimal("300.00")
    [warning] = shortfall_warnings(plan)
    assert "planned 60 covers less than the 100 needed" in warning and "budget" in warning


def test_plan_warns_without_the_sent_order_too():
    plan = service(paper_state(budget="300.00")).plan_orders()
    assert plan["orders"][0]["lines"][0]["needed_quantity"] == 160
    assert len(shortfall_warnings(plan)) == 1


def test_plan_ignores_a_sent_order_arriving_after_the_deadline():
    with_late = service(paper_state(budget="300.00", on_order=200), [sent_paper_order("2026-03-16")]).plan_orders()
    without = service(paper_state(budget="300.00")).plan_orders()
    assert with_late["orders"] == without["orders"]
    assert len(shortfall_warnings(with_late)) == 1


def test_plan_gives_no_shortfall_warning_when_the_budget_allows_the_full_cover():
    plan = service(paper_state(on_order=200), [sent_paper_order("2026-03-12")]).plan_orders()
    line = plan["orders"][0]["lines"][0]
    assert line["quantity"] == line["needed_quantity"] == 100
    assert "warnings" not in plan


def test_plan_skips_a_sku_already_covered_by_orders_arriving_in_time():
    plan = service(paper_state(on_order=400), [sent_paper_order("2026-03-02", 400)]).plan_orders()
    assert plan["orders"] == [] and "warnings" not in plan


def test_plan_reports_days_no_order_can_cover():
    # 10 reams run out on March 1; nothing ordered today arrives before March 3.
    plan = service(paper_state(on_hand=10)).plan_orders()
    assert any("runs out on 2026-03-01" in w and "cannot be covered" in w for w in plan["warnings"])


def test_plan_warns_when_the_trusted_cap_limits_cover():
    api = InventoryService(FakeClient(paper_state(), usage={PAPER: 1100}))
    plan = api.plan_orders()
    assert plan["orders"][0]["lines"][0]["quantity"] == 100
    assert any("trusted SKU cap" in w for w in plan["warnings"])


# --- DONE WHEN 3: with nothing on order, results are unchanged -----------------------------------

def test_disruption_baseline_with_nothing_on_order_is_unchanged():
    # North's trusted 21-day delay rules it out; West covers 20/day * 14 + 40 - 160 = 160 reams.
    # (The exercise text quotes 520 reams for $2,937 from the course's reference data; on this
    # repository's fixtures the unchanged result is 160 reams from West for $896.00.)
    plan = service(paper_state(north_lead=21)).plan_orders()
    assert [o["supplier_code"] for o in plan["orders"]] == ["WEST"]
    assert plan["orders"][0]["lines"][0]["quantity"] == 160
    assert plan["total"] == "896.00" and plan["fits_budget"] and "warnings" not in plan


# --- Agent-facing text ---------------------------------------------------------------------------

def test_system_prompt_and_summaries_surface_the_warnings():
    assert "Sent orders count only from the day they arrive" in SYSTEM_INSTRUCTIONS
    plan = service(paper_state(budget="300.00", on_order=200), [sent_paper_order("2026-03-12")]).plan_orders()
    summary = summarize_tool_result("plan_orders", json.dumps(plan))
    assert "NORTH PAPER-LETTER 60/100 needed" in summary and "1 warning(s)" in summary
    reorder = service(paper_state(on_hand=80, on_order=200), [sent_paper_order("2026-03-12")]).reorder_point(PAPER, "WEST")
    text = summarize_tool_result("reorder_point", json.dumps(reorder))
    assert "position 80" in text and "reorder needed" in text and "200 on order arrives after" in text


# --- PostgreSQL integration (explicit disposable TEST_DATABASE_URL only) -------------------------

URL = os.environ.get("TEST_DATABASE_URL")
needs_db = pytest.mark.skipif(not URL, reason="Set TEST_DATABASE_URL to an explicitly configured disposable PostgreSQL database")


class PgClient:
    """InventoryService client that calls the public RPC wrappers over one psycopg connection."""

    def __init__(self, conn):
        self.conn = conn

    def rpc(self, name, args=None):
        args = args or {}
        call = ", ".join(f"{key} => %s" for key in args)
        values = [json.dumps(v) if isinstance(v, (list, dict)) else v for v in args.values()]
        data = self.conn.execute(f"SELECT public.{name}({call})", values).fetchone()[0]
        return type("Query", (), {"execute": lambda _self: type("R", (), {"data": data})()})()


def _connect():
    import psycopg

    if "fosltkglzeutsegrcgfx" in (urlparse(URL).hostname or "").lower():
        pytest.fail("Refusing the live club-chatbot Supabase project")
    return psycopg.connect(URL)


def _sent_paper_order(conn, due_on):
    po = conn.execute("SELECT public.inventory_agent_create_draft('NORTH','task4:NORTH',"
                      "'[{\"sku\":\"PAPER-LETTER\",\"quantity\":200}]'::jsonb)").fetchone()[0]
    assert conn.execute("SELECT public.inventory_agent_send_order(%s)", (po,)).fetchone()[0] is True
    # Stand in for a supplier-confirmed late delivery; the order's own due date was March 3.
    conn.execute("UPDATE inventory.purchase_orders SET due_on=%s WHERE po_id=%s", (due_on, po))


@needs_db
def test_db_reorder_point_counts_a_sent_order_only_from_its_arrival():
    conn = _connect()
    try:
        conn.execute("SELECT public.inventory_agent_admin_reset('injection')")
        conn.execute("UPDATE inventory.stock SET on_hand=80 WHERE sku='PAPER-LETTER'")
        _sent_paper_order(conn, "2026-03-12")
        api = InventoryService(PgClient(conn))
        assert api.state()["products"][[p["sku"] for p in api.state()["products"]].index(PAPER)]["on_order"] == 200
        assert api.predict_stockout(PAPER)["stockout_date"] == "2026-03-05"
        result = api.reorder_point(PAPER, "WEST")
        assert (result["inventory_position"], result["reorder_point"], result["reorder_needed"]) == (80, "100.00", True)
    finally:
        conn.rollback()
        conn.close()


@needs_db
@pytest.mark.parametrize("due_on", ["2026-03-12", "2026-03-16"])
def test_db_plan_warns_when_300_dollars_cannot_cover_the_deadline(due_on):
    conn = _connect()
    try:
        conn.execute("SELECT public.inventory_agent_admin_reset('injection')")
        _sent_paper_order(conn, due_on)
        # Leave exactly $300 of budget after the $1,000 already reserved by the sent order.
        conn.execute("UPDATE inventory.demo_state SET budget=(SELECT sum(total) FROM inventory.purchase_orders)+300")
        plan = InventoryService(PgClient(conn)).plan_orders()
        assert plan["budget_remaining"] == "300.00"
        assert Decimal(plan["total"]) <= Decimal("300.00")
        assert len(shortfall_warnings(plan)) == 1
    finally:
        conn.rollback()
        conn.close()


@needs_db
def test_db_disruption_plan_with_nothing_on_order_is_unchanged():
    conn = _connect()
    try:
        conn.execute("SELECT public.inventory_agent_admin_reset('disruption')")
        plan = InventoryService(PgClient(conn)).plan_orders()
        assert [(o["supplier_code"], o["lines"][0]["quantity"]) for o in plan["orders"]] == [("WEST", 160)]
        assert plan["total"] == "896.00" and "warnings" not in plan
    finally:
        conn.rollback()
        conn.close()
