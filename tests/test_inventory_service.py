from datetime import date, timedelta
from decimal import Decimal
import json
from pathlib import Path
import pytest
from inventory_agent.service import InventoryService, eoq_quantity
from inventory_agent.tools import build_model_tools, CreateOrderArgs

class FakeClient:
    def __init__(self, state, orders=None, usage=None):
        self.data = state; self.orders = orders or []; self.usage = usage or {}; self.rpc_calls = []
    def rpc(self, name, args):
        self.rpc_calls.append((name, args))
        if name == "inventory_agent_create_draft":
            # Mirror supabase-py's JSON encoding of PostgREST RPC parameters.
            json.dumps(args)
        outer=self
        class Query:
            def execute(self):
                if name == "inventory_agent_get_state": return type("R", (), {"data": outer.data})()
                if name == "inventory_agent_get_open_orders": return type("R", (), {"data": outer.orders})()
                if name == "inventory_agent_get_order_usage": return type("R", (), {"data": outer.usage})()
                return type("R", (), {"data": True})()
        return Query()

def fixture_state():
    end=date(2026,3,1)
    sales=[{"date":(end-timedelta(days=i)).isoformat(),"units":0,"annotation":None} for i in range(90)]
    sales[20]["units"]=1000
    sales[10]["units"]=900; sales[10]["annotation"]="one-off extra sale"
    products=[{"sku":"PEN-BLU","name":"Blue Pen","unit":"box","active":True,"on_hand":0,"on_order":0,"safety_stock":0,"daily_sales":sales}]
    for sku,name in [("NOTE-A","Notebook"),("MARK-A","Marker")]:
        products.append({"sku":sku,"name":name,"unit":"unit","active":True,"on_hand":0,"on_order":0,"safety_stock":0,"daily_sales":[dict(x,units=0) for x in sales]})
    def offer(sku, price, breaks=()): return {"sku":sku,"unit_price":str(price),"pack_size":1,"moq":1,"lead_time_days":2,"price_breaks":[{"min_qty":q,"unit_price":str(p)} for q,p in breaks]}
    supplier={"supplier_code":"DESK","name":"Desk Essentials","ordering_fee":"20.00","shipping_fee":"30.00","free_shipping_threshold":"600.00","min_order_value":"0.00","offers":[offer("PEN-BLU",1,[(500,.95)]),offer("NOTE-A",3),offer("MARK-A",2)]}
    return {"run_id":"00000000-0000-0000-0000-000000000001","scenario":"consolidation","simulated_date":"2026-03-01","deadline":"2026-03-15","currency":"USD","budget":"20000.00","budget_reserved":"0.00","active_skus":["PEN-BLU","NOTE-A","MARK-A"],"trusted_cumulative_caps":{"PEN-BLU":1200},"products":products,"suppliers":[supplier],"supplier_messages":[]}

@pytest.fixture
def service(): return InventoryService(FakeClient(fixture_state()))

def test_reset_scenario_uses_scoped_admin_rpc():
    client = FakeClient(fixture_state())
    service = InventoryService(client)
    assert service.reset_scenario("anomaly") == "True"
    assert client.rpc_calls == [("inventory_agent_admin_reset", {"p_scenario": "anomaly"})]

def test_reset_migration_adds_predicates_to_all_table_clears():
    migration_path = Path(__file__).parents[1] / "migrations" / "20261129154827_inventory_agent_reset_delete_predicates.sql"
    migration = migration_path.read_text(encoding="utf-8")
    table_names = (
        "agent_decisions", "po_lines", "purchase_orders", "demo_state", "supplier_messages",
        "sales_history", "stock", "price_breaks", "supplier_products", "products", "suppliers",
    )
    assert "format('DELETE FROM %I WHERE true;', v_table)" in migration
    assert "v_count <> 11" in migration
    assert all(f"'{name}'" in migration for name in table_names)

def test_eoq_reference_1000_10_2():
    assert eoq_quantity(Decimal(1000),Decimal(10),Decimal(10),Decimal("0.2")) == Decimal(100)

def test_rounding_and_price_break_quote(service):
    assert service._step_qty({"pack_size":6,"moq":10},11)==12
    quote=service.order_total_cost("DESK",[{"sku":"PEN-BLU","quantity":500}])
    assert quote["lines"][0]["unit_price"]=="0.95"

def test_zero_demand_eoq_and_stockout(service):
    result=service.calculate_eoq("NOTE-A","DESK")
    assert Decimal(result["suppliers"][0]["eoq"])==0
    assert service.predict_stockout("NOTE-A")["stockout_date"] is None

def test_annotated_exclusion_validated_and_denominator_stays_90(service):
    baseline=service.estimate_demand("PEN-BLU")
    excluded=service.estimate_demand("PEN-BLU",["2026-02-19"])
    assert baseline["days"]==excluded["days"]==90
    assert Decimal(baseline["average_daily_demand"])>Decimal(excluded["average_daily_demand"])
    with pytest.raises(ValueError): service.estimate_demand("PEN-BLU",["2026-02-20"])

def test_eoq_uses_the_same_annotated_sales_exclusion_as_demand(service):
    baseline = service.calculate_eoq("PEN-BLU", "DESK")
    excluded = service.calculate_eoq("PEN-BLU", "DESK", exclude_sales_ids=["2026-02-19"])
    assert baseline["demand"]["excluded_sales_ids"] == []
    assert excluded["demand"]["excluded_sales_ids"] == ["2026-02-19"]
    assert Decimal(baseline["demand"]["annual_demand"]) > Decimal(excluded["demand"]["annual_demand"])
    assert Decimal(baseline["suppliers"][0]["eoq"]) > Decimal(excluded["suppliers"][0]["eoq"])

def test_consolidation_one_fee_and_shipping(service):
    lines=[{"sku":"PEN-BLU","quantity":100},{"sku":"NOTE-A","quantity":100},{"sku":"MARK-A","quantity":100}]
    basket=service.order_total_cost("DESK",lines)
    separate=sum(Decimal(service.order_total_cost("DESK",[line])["total"]) for line in lines)
    assert Decimal(basket["total"])==620
    assert separate==750

def test_invalid_quantities_and_duplicate_lines_rejected(service):
    with pytest.raises(ValueError): service.order_total_cost("DESK",[{"sku":"PEN-BLU","quantity":1.5}])
    with pytest.raises(ValueError): service.order_total_cost("DESK",[{"sku":"PEN-BLU","quantity":1},{"sku":"PEN-BLU","quantity":2}])
    with pytest.raises(ValueError): service.order_total_cost("DESK",[{"sku":"PEN-BLU","quantity":0}])

def test_create_purchase_order_tool_converts_nested_pydantic_lines_to_json(service):
    client = service.client
    tool = next(tool for tool in build_model_tools(service) if tool.name == "create_purchase_order")
    result = tool.invoke({
        "supplier_code": "DESK",
        "idempotency_key": "consolidation:DESK",
        "lines": [{"sku": "PEN-BLU", "quantity": 10}],
    })
    assert result == "True"
    params = client.rpc_calls[-1][1]
    assert params["p_lines"] == [{"sku": "PEN-BLU", "quantity": 10}]
    assert json.loads(json.dumps(params["p_lines"])) == params["p_lines"]

def test_model_tool_schemas_exclude_admin_and_overrides(service):
    tools=build_model_tools(service)
    assert len(tools)==13
    assert {t.name for t in tools}.isdisjoint({"reset_scenario","receive_due","advance_clock"})
    for forbidden in ({"budget_override":1},{"quantity_cap_override":999},{"client_key":"secret"},{"sql":"select 1"}):
        with pytest.raises(Exception): CreateOrderArgs(supplier_code="DESK",idempotency_key="k",lines=[],**forbidden)

def test_scheduled_receipt_applies_at_start_of_due_day():
    state=fixture_state(); state["products"][0]["on_hand"]=5
    for r in state["products"][0]["daily_sales"]: r["units"]=2
    api=InventoryService(FakeClient(state,[{"status":"sent","due_on":"2026-03-03","lines":[{"sku":"PEN-BLU","quantity":10}]}]))
    assert api.predict_stockout("PEN-BLU")["stockout_date"]=="2026-03-08"

def test_disruption_switches_to_west_and_plan_respects_budget():
    state=fixture_state(); state["scenario"]="disruption"; state["active_skus"]=["PAPER-A"]
    state["trusted_cumulative_caps"]["PAPER-A"]=1200
    sales=[{"date":(date(2026,3,1)-timedelta(days=i)).isoformat(),"units":20,"annotation":None} for i in range(90)]
    paper={"sku":"PAPER-A","name":"Paper","unit":"ream","active":True,"on_hand":160,"on_order":0,"safety_stock":40,"daily_sales":sales}
    state["products"].append(paper)
    def offer(code, price, lead): return {"sku":"PAPER-A","unit_price":str(price),"pack_size":1,"moq":1,"lead_time_days":lead,"price_breaks":[]}
    north={"supplier_code":"NORTH","name":"North","ordering_fee":"0","shipping_fee":"0","free_shipping_threshold":"0","min_order_value":"0","offers":[offer("NORTH",5,21)]}
    west={"supplier_code":"WEST","name":"West","ordering_fee":"0","shipping_fee":"0","free_shipping_threshold":"0","min_order_value":"0","offers":[offer("WEST",5.6,3)]}
    state["suppliers"] += [north,west]
    api=InventoryService(FakeClient(state))
    plan=api.plan_orders()
    assert [o["supplier_code"] for o in plan["orders"]]==["WEST"]
    state["budget"]="500.00"
    tight=InventoryService(FakeClient(state)).plan_orders()
    assert tight["fits_budget"]
    assert Decimal(tight["total"])<=Decimal("500.00")
    capped=InventoryService(FakeClient(state,usage={"PAPER-A":1200})).plan_orders()
    assert capped["orders"]==[]
