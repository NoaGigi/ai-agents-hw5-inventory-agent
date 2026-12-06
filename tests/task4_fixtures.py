"""Seed-faithful paper fixtures for the Task 4 tests (orders count from the day they arrive).

The numbers mirror inventory.reset_demo (migration 20261127130121): paper starts at 160 reams with
40 safety stock and sells 20 + ((isodow % 3) - 1) reams a day; North sells it for $5.00 (2-day lead,
$4.80 from 500), West for $5.60 (3-day lead); neither charges a fee or shipping. The simulated date
is March 1, 2026 and the deadline is March 15.
"""
from __future__ import annotations

import json
from datetime import date, timedelta

TODAY = date(2026, 3, 1)


def paper_units(day: date) -> int:
    return 20 + (day.isoweekday() % 3) - 1


class FakeClient:
    """Answers the read RPCs InventoryService needs, from an in-memory state."""

    def __init__(self, state, orders=None, usage=None):
        self.data = state
        self.orders = orders or []
        self.usage = usage or {}
        self.rpc_calls = []

    def rpc(self, name, args):
        self.rpc_calls.append((name, args))
        json.dumps(args)
        data = {
            "inventory_agent_get_state": self.data,
            "inventory_agent_get_open_orders": self.orders,
            "inventory_agent_get_order_usage": self.usage,
        }.get(name, True)
        return type("Query", (), {"execute": lambda _self: type("R", (), {"data": data})()})()


def paper_state(*, on_hand=160, budget="20000.00", scenario="disruption", north_lead=2, on_order=0):
    sales = [{"date": (TODAY - timedelta(days=i)).isoformat(), "units": paper_units(TODAY - timedelta(days=i)),
              "annotation": None} for i in range(1, 181)]
    paper = {"sku": "PAPER-LETTER", "name": "Letter paper, 500-sheet ream", "unit": "ream", "active": True,
             "on_hand": on_hand, "on_order": on_order, "safety_stock": 40, "daily_sales": sales}

    def supplier(code, name, price, lead, breaks=()):
        offer = {"sku": "PAPER-LETTER", "unit_price": f"{price:.2f}", "pack_size": 1, "moq": 1,
                 "lead_time_days": lead, "master_lead_time_days": 2 if code == "NORTH" else 3,
                 "price_breaks": [{"min_qty": q, "unit_price": f"{p:.2f}"} for q, p in breaks]}
        return {"supplier_code": code, "name": name, "ordering_fee": "0.00", "shipping_fee": "0.00",
                "free_shipping_threshold": "0.00", "min_order_value": "0.00", "offers": [offer]}

    return {
        "run_id": "00000000-0000-0000-0000-000000000004", "scenario": scenario,
        "simulated_date": TODAY.isoformat(), "deadline": "2026-03-15", "currency": "USD",
        "budget": budget, "budget_reserved": "0.00", "active_skus": ["PAPER-LETTER"],
        "trusted_cumulative_caps": {"PAPER-LETTER": 1200}, "products": [paper],
        "suppliers": [supplier("NORTH", "North Paper", 5.00, north_lead, [(500, 4.80)]),
                      supplier("WEST", "West Supply", 5.60, 3)],
        "supplier_messages": [],
    }


def sent_paper_order(due_on: str, quantity: int = 200):
    return {"po_id": "po-task4", "status": "sent", "supplier_code": "NORTH", "due_on": due_on,
            "lines": [{"sku": "PAPER-LETTER", "quantity": quantity}]}
