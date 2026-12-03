"""Optional PostgreSQL integration tests. TEST_DATABASE_URL must be explicit and disposable."""
import json
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from urllib.parse import urlparse

import pytest

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not URL,
    reason="Set TEST_DATABASE_URL to an explicitly configured disposable PostgreSQL database",
)


def connect():
    import psycopg

    host = (urlparse(URL).hostname or "").lower()
    if "fosltkglzeutsegrcgfx" in host:
        pytest.fail("Refusing the live club-chatbot Supabase project")
    return psycopg.connect(URL)


def test_rpc_guards_idempotency_receipt_and_rollback():
    conn = connect()
    try:
        cur = conn.cursor()
        cur.execute("SELECT to_regclass('inventory.demo_state')")
        assert cur.fetchone()[0] is not None, "Apply migrations to the disposable database first"
        cur.execute("SELECT count(*) FROM inventory.purchase_orders")
        assert cur.fetchone()[0] == 0, "TEST_DATABASE_URL must point to an empty disposable DB"
        cur.execute("SELECT public.inventory_agent_admin_reset('budget')")
        cur.execute("SAVEPOINT invalid_order")
        with pytest.raises(Exception):
            cur.execute("SELECT public.inventory_agent_create_draft('TECH','bad','[{\"sku\":\"TONER-LASER\",\"quantity\":1.5}]'::jsonb)")
        cur.execute("ROLLBACK TO SAVEPOINT invalid_order")
        cur.execute("SELECT public.inventory_agent_create_draft('TECH','once','[{\"sku\":\"TONER-LASER\",\"quantity\":100}]'::jsonb)")
        po = cur.fetchone()[0]
        cur.execute("SELECT public.inventory_agent_send_order(%s)", (po,))
        assert cur.fetchone()[0] is True
        cur.execute("SELECT public.inventory_agent_send_order(%s)", (po,))
        assert cur.fetchone()[0] is True
        cur.execute("SELECT public.inventory_agent_admin_advance_clock(4)")
        cur.execute("SELECT public.inventory_agent_receive_due_orders()")
        assert cur.fetchone()[0] == 1
        cur.execute("SELECT public.inventory_agent_receive_due_orders()")
        assert cur.fetchone()[0] == 0
        cur.execute("SELECT public.inventory_agent_create_draft('TECH','once','[{\"sku\":\"TONER-LASER\",\"quantity\":100}]'::jsonb)")
        assert cur.fetchone()[0] == po
        cur.execute("SAVEPOINT changed_payload")
        with pytest.raises(Exception):
            cur.execute("SELECT public.inventory_agent_create_draft('TECH','once','[{\"sku\":\"CHAIR-ERG\",\"quantity\":50}]'::jsonb)")
        cur.execute("ROLLBACK TO SAVEPOINT changed_payload")
        cur.execute("SELECT public.inventory_agent_create_draft('NORTH','paper-first','[{\"sku\":\"PAPER-LETTER\",\"quantity\":1000}]'::jsonb)")
        cur.execute("SAVEPOINT split_cap")
        with pytest.raises(Exception):
            cur.execute("SELECT public.inventory_agent_create_draft('WEST','paper-split','[{\"sku\":\"PAPER-LETTER\",\"quantity\":201}]'::jsonb)")
        cur.execute("ROLLBACK TO SAVEPOINT split_cap")
    finally:
        conn.rollback()
        conn.close()


def test_concurrent_budget_enforcement():
    # Two committed drafts compete for $20,000: $11,430 toner and $8,580 chairs.
    with connect() as conn:
        assert conn.execute("SELECT count(*) FROM inventory.purchase_orders").fetchone()[0] == 0, \
            "TEST_DATABASE_URL must point to an empty disposable DB"
        conn.execute("SELECT public.inventory_agent_admin_reset('budget')")
    barrier = Barrier(2)

    def attempt(key, sku, qty):
        with connect() as conn:
            try:
                barrier.wait(timeout=10)
                with conn.transaction():
                    payload = json.dumps([{"sku": sku, "quantity": qty}])
                    conn.execute("SELECT public.inventory_agent_create_draft('TECH',%s,%s::jsonb)", (key, payload))
                return True
            except Exception:
                return False

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, [("race-toner", "TONER-LASER", 100), ("race-chair", "CHAIR-ERG", 50)]))
        assert sum(results) == 1
        with connect() as conn:
            total = conn.execute("SELECT sum(total) FROM inventory.purchase_orders").fetchone()[0]
            assert total <= 20000
    finally:
        with connect() as conn:
            conn.execute("SELECT public.inventory_agent_admin_reset('disruption')")


# --- Exercise 6, Task 2: sales continue over time -------------------------------------

PAPER_WEEK = [20, 20, 21, 19, 20, 21, 19]  # seed weekday rule, Sunday March 1 .. Saturday March 7


class _PgRpcClient:
    """Minimal supabase-like client that calls the public RPCs over one psycopg cursor."""

    def __init__(self, cur):
        self.cur = cur

    def rpc(self, name, args):
        assert name.startswith("inventory_agent_") and name.isidentifier()
        cur = self.cur
        params = ", ".join(f"{key} => %s" for key in args)
        values = [json.dumps(v) if isinstance(v, (list, dict)) else v for v in args.values()]

        class Query:
            def execute(self):
                cur.execute(f"SELECT public.{name}({params})", values)
                return type("R", (), {"data": cur.fetchone()[0]})()
        return Query()


def _paper_rows(cur, first, last):
    cur.execute(
        "SELECT sale_date::text, units, unmet_demand FROM inventory.sales_history "
        "WHERE sku='PAPER-LETTER' AND sale_date BETWEEN %s AND %s ORDER BY sale_date",
        (first, last),
    )
    return cur.fetchall()


def _on_hand(cur, sku="PAPER-LETTER"):
    cur.execute("SELECT on_hand FROM inventory.stock WHERE sku=%s", (sku,))
    return cur.fetchone()[0]


def test_clock_sells_the_seed_pattern_records_unmet_demand_and_feeds_estimate_demand():
    from inventory_agent.service import InventoryService

    conn = connect()
    try:
        cur = conn.cursor()
        cur.execute("SELECT public.inventory_agent_admin_reset('disruption')")
        cur.execute("SELECT count(*), max(sale_date)::text FROM inventory.sales_history")
        assert cur.fetchone() == (2160, "2026-02-28")

        cur.execute("SELECT public.inventory_agent_admin_advance_clock(7)")
        assert str(cur.fetchone()[0]) == "2026-03-08"
        cur.execute(
            "SELECT p.sku, count(h.sale_date) FROM inventory.products p LEFT JOIN inventory.sales_history h "
            "ON h.sku=p.sku AND h.sale_date BETWEEN '2026-03-01' AND '2026-03-07' GROUP BY p.sku"
        )
        assert {count for _, count in cur.fetchall()} == {7}
        assert [units for _, units, _ in _paper_rows(cur, "2026-03-01", "2026-03-07")] == PAPER_WEEK
        assert _on_hand(cur) == 160 - sum(PAPER_WEEK) == 20

        cur.execute("SELECT public.inventory_agent_admin_advance_clock(2)")
        assert _paper_rows(cur, "2026-03-08", "2026-03-09") == [("2026-03-08", 20, 0), ("2026-03-09", 0, 20)]
        assert _on_hand(cur) == 0
        cur.execute("SELECT count(*) FROM inventory.stock WHERE on_hand < 0")
        assert cur.fetchone()[0] == 0
        cur.execute(
            "SELECT count(*) FROM inventory.sales_history WHERE sale_date >= '2026-03-01' "
            "AND units + unmet_demand <> inventory.seed_daily_demand(sku, sale_date)"
        )
        assert cur.fetchone()[0] == 0

        demand = InventoryService(_PgRpcClient(cur)).estimate_demand("PAPER-LETTER")
        assert (demand["window_start"], demand["window_end"]) == ("2025-12-10", "2026-03-09")
        cur.execute(
            "SELECT sum(units) FROM inventory.sales_history WHERE sku='PAPER-LETTER' "
            "AND sale_date BETWEEN '2025-12-10' AND '2026-03-09'"
        )
        assert demand["units"] == cur.fetchone()[0]
        march = _paper_rows(cur, "2026-03-01", "2026-03-09")
        assert sum(units for _, units, _ in march) == 160  # sold, not demanded: March 9 was unmet
    finally:
        conn.rollback()
        conn.close()


def test_delivery_due_on_a_day_is_received_before_that_days_sales():
    conn = connect()
    try:
        cur = conn.cursor()
        cur.execute("SELECT public.inventory_agent_admin_reset('disruption')")
        cur.execute("SELECT public.inventory_agent_admin_advance_clock(5)")  # sells March 1-5
        assert _on_hand(cur) == 60
        cur.execute(
            "SELECT public.inventory_agent_create_draft('WEST','disruption:WEST',"
            "'[{\"sku\":\"PAPER-LETTER\",\"quantity\":50}]'::jsonb)"
        )
        po = cur.fetchone()[0]
        cur.execute("SELECT public.inventory_agent_send_order(%s)", (po,))
        cur.execute("SELECT due_on::text FROM inventory.purchase_orders WHERE po_id=%s", (po,))
        assert cur.fetchone()[0] == "2026-03-09"
        cur.execute("SELECT public.inventory_agent_admin_advance_clock(4)")  # March 6-9
        assert _paper_rows(cur, "2026-03-08", "2026-03-09") == [("2026-03-08", 20, 0), ("2026-03-09", 20, 0)]
        cur.execute("SELECT status, received_on::text FROM inventory.purchase_orders WHERE po_id=%s", (po,))
        assert cur.fetchone() == ("received", "2026-03-09")
        assert _on_hand(cur) == 30
        cur.execute("SELECT public.inventory_agent_receive_due_orders()")
        assert cur.fetchone()[0] == 0
    finally:
        conn.rollback()
        conn.close()


def test_clock_passes_march_15_and_keeps_the_weekday_pattern():
    conn = connect()
    try:
        cur = conn.cursor()
        cur.execute("SELECT public.inventory_agent_admin_reset('budget')")
        cur.execute("SELECT public.inventory_agent_admin_advance_clock(28)")
        assert str(cur.fetchone()[0]) == "2026-03-29"
        for first, last in (("2026-03-15", "2026-03-21"), ("2026-03-22", "2026-03-28")):
            assert [units + unmet for _, units, unmet in _paper_rows(cur, first, last)] == PAPER_WEEK
        cur.execute("SELECT count(*) FROM inventory.sales_history WHERE sale_date >= '2026-03-01'")
        assert cur.fetchone()[0] == 12 * 28
        cur.execute("SELECT count(*) FROM inventory.stock WHERE on_hand < 0")
        assert cur.fetchone()[0] == 0
    finally:
        conn.rollback()
        conn.close()
