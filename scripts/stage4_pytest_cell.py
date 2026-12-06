# Optional offline pytest cell for the self-contained Stage 4 notebook.
# Uses the already defined InventoryService/eoq_quantity and an in-memory fake client.
import tempfile
from pathlib import Path
import sys
import types
import pytest

_STAGE4_RPC_CALLS = []

class _OfflineQuery:
    def __init__(self, client, name):
        self.client, self.name = client, name

    def execute(self):
        self.client.calls.append(self.name)
        _STAGE4_RPC_CALLS.append(self.name)
        if self.name == "inventory_agent_get_state":
            return type("Result", (), {"data": self.client.data})()
        if self.name == "inventory_agent_get_open_orders":
            return type("Result", (), {"data": []})()
        raise AssertionError(f"Unexpected RPC in offline unit test: {self.name}")

class _OfflineClient:
    def __init__(self, data):
        self.data, self.calls = data, []

    def rpc(self, name, args):
        return _OfflineQuery(self, name)

def _stage4_make_service():
    from datetime import date, timedelta
    end = date(2026, 3, 1)
    sales = [
        {"date": (end - timedelta(days=i)).isoformat(), "units": 10, "annotation": None}
        for i in range(90)
    ]
    annotated_date = date(2026, 2, 14).isoformat()
    next(row for row in sales if row["date"] == annotated_date).update(
        units=910, annotation="One-off extra sale"
    )
    products = [
        {"sku": "PEN-BLU", "name": "Blue pens", "unit": "box", "active": True,
         "on_hand": 100, "on_order": 0, "safety_stock": 20, "daily_sales": sales},
        {"sku": "NOTEBOOK-A5", "name": "Notebook", "unit": "unit", "active": True,
         "on_hand": 80, "on_order": 0, "safety_stock": 10,
         "daily_sales": [dict(row, units=0) for row in sales]},
        {"sku": "MARKER-SET", "name": "Markers", "unit": "set", "active": True,
         "on_hand": 60, "on_order": 0, "safety_stock": 10,
         "daily_sales": [dict(row, units=0) for row in sales]},
    ]
    offers = [
        {"sku": "PEN-BLU", "unit_price": "1.00", "pack_size": 1, "moq": 1,
         "lead_time_days": 2, "price_breaks": [{"min_qty": 500, "unit_price": "0.95"}]},
        {"sku": "NOTEBOOK-A5", "unit_price": "3.00", "pack_size": 1, "moq": 1,
         "lead_time_days": 2, "price_breaks": []},
        {"sku": "MARKER-SET", "unit_price": "2.00", "pack_size": 1, "moq": 1,
         "lead_time_days": 2, "price_breaks": []},
    ]
    state = {
        "run_id": "offline", "scenario": "consolidation", "simulated_date": "2026-03-01",
        "deadline": "2026-03-15", "currency": "USD", "budget": "20000.00",
        "budget_reserved": "0.00", "active_skus": [p["sku"] for p in products],
        "trusted_cumulative_caps": {"PEN-BLU": 1200}, "products": products,
        "suppliers": [{"supplier_code": "DESK", "name": "Desk Essentials",
            "ordering_fee": "20.00", "shipping_fee": "30.00",
            "free_shipping_threshold": "600.00", "min_order_value": "0.00", "offers": offers}],
        "supplier_messages": [],
    }
    return InventoryService(_OfflineClient(state))

_stage4_test_api = types.ModuleType("_stage4_test_api")
_stage4_test_api.make_service = _stage4_make_service
_stage4_test_api.eoq_quantity = eoq_quantity
sys.modules[_stage4_test_api.__name__] = _stage4_test_api

_test_source = '''
from decimal import Decimal
import pytest
from _stage4_test_api import make_service as _stage4_make_service, eoq_quantity as _stage4_eoq_quantity

def test_eoq_reference_value():
    assert _stage4_eoq_quantity(Decimal(1000), Decimal(10), Decimal(10), Decimal("0.2")) == Decimal(100)

def test_consolidation_prices_and_all_unit_break():
    service = _stage4_make_service()
    lines = [{"sku": "PEN-BLU", "quantity": 100}, {"sku": "NOTEBOOK-A5", "quantity": 100}, {"sku": "MARKER-SET", "quantity": 100}]
    assert service.order_total_cost("DESK", lines)["total"] == "620.00"
    assert sum(Decimal(service.order_total_cost("DESK", [line])["total"]) for line in lines) == Decimal("750.00")
    assert service.order_total_cost("DESK", [{"sku": "PEN-BLU", "quantity": 500}])["lines"][0]["unit_price"] == "0.95"

def test_annotated_exclusion_changes_demand_and_eoq_but_keeps_90_days():
    service = _stage4_make_service()
    before = service.estimate_demand("PEN-BLU")
    after = service.estimate_demand("PEN-BLU", ["2026-02-14"])
    eoq_before = service.calculate_eoq("PEN-BLU", "DESK")
    eoq_after = service.calculate_eoq("PEN-BLU", "DESK", exclude_sales_ids=["2026-02-14"])
    assert before["days"] == after["days"] == 90
    assert before["units"] > after["units"]
    assert Decimal(eoq_before["suppliers"][0]["eoq"]) > Decimal(eoq_after["suppliers"][0]["eoq"])

def test_invalid_quantity_is_rejected():
    with pytest.raises(ValueError):
        _stage4_make_service().order_total_cost("DESK", [{"sku": "PEN-BLU", "quantity": 1.5}])

def test_zero_demand_has_no_stockout():
    service = _stage4_make_service()
    assert Decimal(service.calculate_eoq("NOTEBOOK-A5", "DESK")["suppliers"][0]["eoq"]) == 0
    assert service.predict_stockout("NOTEBOOK-A5")["stockout_date"] is None
'''
with tempfile.TemporaryDirectory() as _pytest_dir:
    _pytest_file = Path(_pytest_dir) / "test_stage4_offline_unit.py"
    _pytest_file.write_text(_test_source, encoding="utf-8")
    # Each run writes the test module to a new temp folder. Drop any module cached by an
    # earlier run of this cell, or pytest raises "import file mismatch" on a rerun.
    sys.modules.pop("test_stage4_offline_unit", None)
    try:
        PYTEST_RESULT = pytest.main(["-q", "-p", "no:cacheprovider", str(_pytest_file)])
    finally:
        sys.modules.pop("test_stage4_offline_unit", None)
        sys.modules.pop(_stage4_test_api.__name__, None)
assert PYTEST_RESULT == pytest.ExitCode.OK
assert set(_STAGE4_RPC_CALLS).issubset({"inventory_agent_get_state", "inventory_agent_get_open_orders"})
print("Offline pytest passed; all database calls used the fake read-only client and no model was called.")
