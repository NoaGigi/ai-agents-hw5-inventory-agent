"""Exercise 6, Task 2: sales continue over time (unit level, no database).

The day simulation itself runs in PostgreSQL (migration 20261203120000); the database
checks for it live in test_inventory_integration.py and tests/transactional_order_guards.sql.
These tests pin the seed weekday rule, the "today, not yet sold" demand window and
stockout rule in InventoryService, and the migration text that implements the clock.
"""
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
import re

import pytest

from inventory_agent.service import InventoryService

ROOT = Path(__file__).parents[1]
SEED_MIGRATION = ROOT / "migrations" / "20261127130121_inventory_agent_stage1_fixtures_api.sql"
TASK2_MIGRATION = ROOT / "migrations" / "20261203120000_inventory_agent_daily_sales_simulation.sql"
MARCH_1 = date(2026, 3, 1)


def seed_demand(sku: str, day: date) -> int:
    """Python mirror of inventory.seed_daily_demand (the seed's weekday rule)."""
    isodow = day.isoweekday()
    if sku == "PAPER-LETTER":
        return 20 + (isodow % 3 - 1)
    if sku == "PEN-BLU":
        return 10 + (isodow % 5 - 2)
    if sku == "NOTEBOOK-A5":
        return 6 + (isodow % 3 - 1)
    if sku == "MARKER-SET":
        return 4 + (isodow % 3 - 1)
    return 2 + isodow % 3


def simulate(on_hand: int, sku: str, start: date, days: int, receipts=None):
    """Reference day loop: receive deliveries due on d, then sell min(stock, demand)."""
    receipts = receipts or {}
    rows = []
    for offset in range(days):
        day = start + timedelta(days=offset)
        on_hand += receipts.get(day, 0)
        demand = seed_demand(sku, day)
        sold = min(on_hand, demand)
        on_hand -= sold
        rows.append({"date": day.isoformat(), "units": sold, "unmet_demand": demand - sold})
    return on_hand, rows


def seed_history(sku: str) -> list[dict]:
    """180 seed rows ending February 28, as the Task 2 migration re-seeds them."""
    return [
        {"date": (MARCH_1 - timedelta(days=i)).isoformat(), "units": seed_demand(sku, MARCH_1 - timedelta(days=i)),
         "unmet_demand": 0, "annotation": None}
        for i in range(180, 0, -1)
    ]


class FakeClient:
    def __init__(self, state, open_orders=None):
        self.state, self.open_orders, self.calls = state, open_orders or [], []

    def rpc(self, name, args):
        self.calls.append((name, args))
        data = {"inventory_agent_get_state": self.state,
                "inventory_agent_get_open_orders": self.open_orders}.get(name, "2026-03-08")
        return type("Query", (), {"execute": lambda _self: type("R", (), {"data": data})()})()


def paper_state(simulated_date: str, on_hand: int, daily_sales: list[dict]) -> dict:
    return {
        "run_id": "run", "scenario": "disruption", "simulated_date": simulated_date,
        "deadline": "2026-03-15", "currency": "USD", "budget": "20000.00", "budget_reserved": "0.00",
        "active_skus": ["PAPER-LETTER"], "trusted_cumulative_caps": {"PAPER-LETTER": 1200},
        "products": [{"sku": "PAPER-LETTER", "name": "Paper", "unit": "ream", "active": True,
                      "on_hand": on_hand, "on_order": 0, "safety_stock": 40, "daily_sales": daily_sales}],
        "suppliers": [], "supplier_messages": [],
    }


def flat_paper_history(end_exclusive: date, units: int = 20) -> list[dict]:
    return [{"date": (end_exclusive - timedelta(days=i)).isoformat(), "units": units, "annotation": None}
            for i in range(90, 0, -1)]


# --- The seed weekday rule -------------------------------------------------------------

def test_march_1_is_a_sunday_and_paper_follows_the_seed_weekday_rule():
    assert MARCH_1.isoweekday() == 7
    week = [seed_demand("PAPER-LETTER", MARCH_1 + timedelta(days=i)) for i in range(7)]
    assert week == [20, 20, 21, 19, 20, 21, 19]  # Sunday .. Saturday
    assert sum(week) == 140


def test_python_rule_matches_the_seed_and_the_migration_sql():
    seed_sql = SEED_MIGRATION.read_text(encoding="utf-8").replace("PEN-BLUE", "PEN-BLU")
    task2_sql = TASK2_MIGRATION.read_text(encoding="utf-8")
    fragments = [
        "'PAPER-LETTER' THEN 20 + ((extract(isodow FROM {d})::int % 3)-1)",
        "'PEN-BLU' THEN 10 + ((extract(isodow FROM {d})::int % 5)-2)",
        "'NOTEBOOK-A5' THEN 6 + ((extract(isodow FROM {d})::int % 3)-1)",
        "'MARKER-SET' THEN 4 + ((extract(isodow FROM {d})::int % 3)-1)",
        "ELSE 2 + (extract(isodow FROM {d})::int % 3) END",
    ]
    for fragment in fragments:
        assert fragment.format(d="d") in seed_sql
        assert fragment.format(d="p_day") in task2_sql


def test_march_1_to_8_sells_seven_rows_per_product_and_leaves_20_reams():
    for sku in ("PAPER-LETTER", "PEN-BLU", "NOTEBOOK-A5", "MARKER-SET", "TONER-LASER"):
        _, rows = simulate(10_000, sku, MARCH_1, 7)
        assert [row["date"] for row in rows] == [f"2026-03-0{i}" for i in range(1, 8)]
    stock, rows = simulate(160, "PAPER-LETTER", MARCH_1, 7)
    assert [row["units"] for row in rows] == [20, 20, 21, 19, 20, 21, 19]
    assert stock == 20


def test_march_8_sells_the_last_20_reams_and_march_9_is_unmet():
    stock, rows = simulate(160, "PAPER-LETTER", MARCH_1, 9)
    assert rows[7] == {"date": "2026-03-08", "units": 20, "unmet_demand": 0}
    assert rows[8] == {"date": "2026-03-09", "units": 0, "unmet_demand": 20}
    assert stock == 0


def test_same_day_delivery_is_sold_on_its_due_date():
    stock, rows = simulate(160, "PAPER-LETTER", MARCH_1, 9, receipts={date(2026, 3, 9): 50})
    assert rows[8] == {"date": "2026-03-09", "units": 20, "unmet_demand": 0}
    assert stock == 30


def test_sales_past_march_15_keep_the_weekday_pattern():
    _, rows = simulate(10_000, "PAPER-LETTER", MARCH_1, 28)
    units = [row["units"] for row in rows]
    assert units[14:21] == units[0:7] == [20, 20, 21, 19, 20, 21, 19]
    assert units[21:28] == units[0:7]


# --- InventoryService: "today, not yet sold" -------------------------------------------

def test_estimate_demand_on_march_10_uses_the_90_days_before_it_including_new_sales():
    stock, simulated = simulate(160, "PAPER-LETTER", MARCH_1, 9)
    history = seed_history("PAPER-LETTER") + simulated
    # A row dated "today" must never be counted; add one to prove the window excludes it.
    history.append({"date": "2026-03-10", "units": 999, "unmet_demand": 0, "annotation": None})
    service = InventoryService(FakeClient(paper_state("2026-03-10", stock, history)))
    result = service.estimate_demand("PAPER-LETTER")
    assert (result["window_start"], result["window_end"], result["days"]) == ("2025-12-10", "2026-03-09", 90)
    expected = sum(row["units"] for row in history if "2025-12-10" <= row["date"] <= "2026-03-09")
    assert result["units"] == expected
    # March 1-9 contribute what was sold (160), not the 180 demanded: March 9 was unmet.
    assert sum(row["units"] for row in simulated) == 160
    assert Decimal(result["average_daily_demand"]) == Decimal(expected) / 90


def test_estimate_demand_on_march_1_ignores_any_march_1_row():
    history = flat_paper_history(MARCH_1) + [{"date": "2026-03-01", "units": 500, "annotation": None}]
    result = InventoryService(FakeClient(paper_state("2026-03-01", 160, history))).estimate_demand("PAPER-LETTER")
    assert (result["window_start"], result["window_end"], result["units"]) == ("2025-12-01", "2026-02-28", 1800)


def test_stockout_is_the_first_day_demand_cannot_be_fully_met():
    history = flat_paper_history(MARCH_1)
    full = InventoryService(FakeClient(paper_state("2026-03-01", 160, history))).predict_stockout("PAPER-LETTER")
    assert (full["stockout_date"], full["days"]) == ("2026-03-09", 8)
    low = InventoryService(FakeClient(paper_state("2026-03-01", 80, history))).predict_stockout("PAPER-LETTER")
    assert (low["stockout_date"], low["days"]) == ("2026-03-05", 4)
    partial = InventoryService(FakeClient(paper_state("2026-03-01", 70, history))).predict_stockout("PAPER-LETTER")
    assert partial["stockout_date"] == "2026-03-04"  # 10 reams left that morning, 20 demanded


def test_projected_delivery_due_on_the_stockout_day_is_sold_that_day():
    history = flat_paper_history(MARCH_1)
    order = [{"status": "sent", "due_on": "2026-03-05", "lines": [{"sku": "PAPER-LETTER", "quantity": 200}]}]
    result = InventoryService(FakeClient(paper_state("2026-03-01", 80, history), order)).predict_stockout("PAPER-LETTER")
    assert result["stockout_date"] == "2026-03-15"  # 280 reams / 20 per day = 14 full days


def test_overdue_unreceived_order_counts_from_today():
    history = flat_paper_history(date(2026, 3, 10))
    order = [{"status": "sent", "due_on": "2026-03-09", "lines": [{"sku": "PAPER-LETTER", "quantity": 40}]}]
    service = InventoryService(FakeClient(paper_state("2026-03-10", 0, history), order))
    assert service.predict_stockout("PAPER-LETTER")["stockout_date"] == "2026-03-12"


def test_advance_clock_calls_the_admin_rpc_and_validates_days():
    client = FakeClient(paper_state("2026-03-01", 160, []))
    service = InventoryService(client)
    assert service.advance_clock(7) == "2026-03-08"
    assert client.calls == [("inventory_agent_admin_advance_clock", {"p_days": 7})]
    for bad in (0, 91, 1.5, True):
        with pytest.raises(ValueError):
            service.advance_clock(bad)
    assert len(client.calls) == 1


# --- The migration that runs the clock -------------------------------------------------

def _function_body(sql: str, name: str) -> str:
    match = re.search(rf"CREATE OR REPLACE FUNCTION inventory\.{re.escape(name)}\(.*?\nEND \$\$;", sql, re.S)
    assert match, name
    return match.group(0)


def test_migration_advances_day_by_day_receiving_before_selling_without_a_deadline_stop():
    sql = TASK2_MIGRATION.read_text(encoding="utf-8")
    body = _function_body(sql, "advance_clock")
    assert "deadline" not in body
    assert "WHILE d<v_target LOOP" in body
    receive, sell = body.index("PERFORM _receive_orders_due_by(d);"), body.index("INSERT INTO sales_history")
    assert receive < sell
    assert "v_sold:=least(r.on_hand,v_demand);" in body
    assert "VALUES(r.sku,d,v_sold,v_demand-v_sold,NULL)" in body
    assert "ADD COLUMN unmet_demand integer NOT NULL DEFAULT 0 CHECK (unmet_demand >= 0)" in sql
    assert "''unmet_demand'',h.unmet_demand" in sql  # get_state exposes it


def test_migration_moves_the_seed_history_to_end_before_march_1():
    sql = TASK2_MIGRATION.read_text(encoding="utf-8")
    assert "generate_series(DATE ''2026-03-01'' - 180, DATE ''2026-03-01'' - 1, interval ''1 day'')" in sql
    assert "<> DATE '2026-02-28'" in sql and "<> 2160" in sql
    assert "units <> inventory.seed_daily_demand(sku, sale_date)" in sql
    seed_sql = SEED_MIGRATION.read_text(encoding="utf-8")
    assert "generate_series(DATE '2026-03-01' - 179, DATE '2026-03-01', interval '1 day')" in seed_sql
