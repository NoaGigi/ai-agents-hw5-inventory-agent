import asyncio
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from inventory_agent.tools import build_model_tools
from inventory_agent.ui import (
    _assert_human_controls_are_not_tools,
    build_gradio_app,
    conversation_from_state,
    handle_advance_clock,
    handle_reset,
    load_thread,
    new_thread_id,
    restore_browser_session,
    start_new_chat,
    turn_config,
)
from inventory_agent.service import InventoryService


def fixture_state():
    return {
        "run_id": "run-initial",
        "scenario": "consolidation",
        "simulated_date": "2026-03-01",
        "currency": "USD",
        "budget": "20000.00",
        "budget_reserved": "0.00",
        "active_skus": ["PEN-BLU"],
        "products": [{
            "sku": "PEN-BLU", "name": "Blue Pen", "on_hand": 5,
            "safety_stock": 2, "daily_sales": [{"units": 2} for _ in range(90)],
        }],
        "suppliers": [{"offers": [{"sku": "PEN-BLU", "lead_time_days": 2}]}],
        "supplier_messages": [],
    }


class FakeGraph:
    def __init__(self, messages=None):
        self.messages = messages or []
        self.configs = []

    def get_state(self, config):
        self.configs.append(config)
        return SimpleNamespace(values={"messages": self.messages})


class FakeService:
    def __init__(self):
        self.current = fixture_state()
        self.current["budget_reserved"] = "125.00"
        self.current["supplier_messages"] = [
            {"supplier": "WEST", "message": "Delivery remains available."}
        ]
        self.current["products"][0].update({"name": "Blue Pen", "on_hand": 5, "safety_stock": 2})
        self.reset_calls = []
        self.seed_calls = []
        self.advance_calls = []
        self.receive_calls = 0
        self.orders = [{
            "po_id": "po-1", "supplier_code": "WEST", "status": "sent",
            "due_on": "2026-03-03", "total": "25.00",
            "lines": [{"sku": "PEN-BLU", "quantity": 10}],
        }]

    def state(self):
        return self.current

    def _run_orders(self):
        return self.orders

    def reset_scenario(self, scenario, seed=None):
        self.reset_calls.append(scenario)
        self.seed_calls.append(seed)
        self.current = dict(self.current, scenario=scenario, run_id=f"run-{len(self.reset_calls)}",
                            message_seed=20260301 if seed is None else seed)

    def _receive_by(self, day):
        received = 0
        for order in self.orders:
            if order["status"] == "sent" and order["due_on"] <= day:
                for line in order["lines"]:
                    product = next(p for p in self.current["products"] if p["sku"] == line["sku"])
                    product["on_hand"] += line["quantity"]
                order["status"] = "received"
                received += 1
        return received

    def advance_clock(self, days):
        # Mirrors the database rule: each passed day receives, then sells 2 units/day.
        self.advance_calls.append(days)
        day = date.fromisoformat(self.current["simulated_date"])
        for _ in range(days):
            self._receive_by(day.isoformat())
            for product in self.current["products"]:
                sold = min(product["on_hand"], 2)
                product["on_hand"] -= sold
                product["daily_sales"].append(
                    {"date": day.isoformat(), "units": sold, "unmet_demand": 2 - sold}
                )
            # Stand-in for the database's seeded messages: one delay notice every third day.
            if day.day % 3 == 0:
                self.current["supplier_messages"].append({
                    "supplier": "NORTH", "date": day.isoformat(), "kind": "delay", "source": "simulated",
                    "sku": "PEN-BLU", "reported_lead_time_days": 9,
                    "message": f"Delay notice from North Paper dated {day.isoformat()}.",
                })
            day += timedelta(days=1)
        self.current["simulated_date"] = day.isoformat()
        return day.isoformat()

    def receive_due(self):
        self.receive_calls += 1
        return self._receive_by(self.current["simulated_date"])


def _runtime(service=None, graph=None, tools=None):
    service = service or FakeService()
    return {
        "service": service,
        "graph": graph or FakeGraph(),
        "tools": tools or [],
        "state": service.state(),
        "checkpoint_pool": None,
    }


def test_thread_and_turn_config_helpers_are_stable_and_validated():
    run = {"scenario": "budget", "run_id": "run-123"}
    assert new_thread_id(run) == new_thread_id(run) == "inventory-budget-run-123"
    assert new_thread_id() != new_thread_id()
    assert turn_config("inventory-budget-run-123", "replenishment", "budget") == {
        "configurable": {
            "thread_id": "inventory-budget-run-123",
            "order_mode": "replenishment",
            "scenario": "budget",
        },
        "recursion_limit": 30,
    }
    with pytest.raises(ValueError):
        turn_config("thread", "unsafe-mode")


def test_reload_restores_browser_thread_from_checkpoint():
    graph = FakeGraph([HumanMessage(content="Check stock"), AIMessage(content="Stock is low.")])
    service = FakeService()
    thread_id, conversation = restore_browser_session(graph, service, "saved-thread")
    assert thread_id == "saved-thread"
    assert conversation == [
        {"role": "user", "content": "Check stock"},
        {"role": "assistant", "content": "Stock is low."},
    ]
    assert graph.configs == [turn_config("saved-thread")]


def test_empty_browser_state_uses_latest_run_thread_and_reads_checkpoint():
    graph = FakeGraph([HumanMessage(content="Prior request")])
    service = FakeService()
    thread_id, conversation = restore_browser_session(graph, service, "")
    assert thread_id == "inventory-consolidation-run-initial"
    assert conversation == [{"role": "user", "content": "Prior request"}]
    assert graph.configs[0] == turn_config(thread_id)


def test_reset_handler_uses_human_service_and_returns_fresh_thread_and_panels():
    service = FakeService()
    runtime = _runtime(service)
    thread_id, panels = handle_reset(runtime, "anomaly", "analysis")
    status, orders, inventory, messages, decisions = panels
    assert service.reset_calls == ["anomaly"]
    assert thread_id == "inventory-anomaly-run-1"
    assert runtime["state"]["scenario"] == "anomaly"
    assert status.startswith("**Simulated Date:** 2026-03-01")
    assert "**Budget Left:** $19,875.00 / $20,000.00 USD" in status
    # The top bar no longer repeats the thread ID or the mode; they have their own controls.
    assert "Thread" not in status and thread_id not in status and "Mode" not in status
    assert orders[0][0] == "po-1"
    assert inventory[0][0] == "PEN-BLU"
    assert messages[0] == ["scenario", "WEST", "Scenario", "Delivery remains available."]
    assert decisions == []


def test_advance_clock_handler_advances_then_receives_and_refreshes_panels():
    service = FakeService()
    runtime = _runtime(service)
    notice, panels = handle_advance_clock(runtime, 2, "saved-thread", "replenishment")
    assert service.advance_calls == [2]
    assert service.receive_calls == 1
    # March 1-2 sell 2 + 2 of the 5 pens; the order due March 3 arrives via receive_due.
    assert notice == (
        "Advanced from 2026-03-01 to 2026-03-03: sold 4 unit(s), "
        "0 unit(s) of demand unmet, received 1 order(s), 0 new supplier message(s)."
    )
    assert "2026-03-03" in panels[0]
    inventory_row = panels[2][0]
    assert inventory_row[2] == 1 + 10
    assert inventory_row[6] == 2  # sold on March 2, the day before the new date
    assert inventory_row[7] == 0
    with pytest.raises(ValueError, match="integer"):
        handle_advance_clock(runtime, 1.5, "saved-thread")


def test_advance_clock_handler_reports_unmet_demand_and_receipts_inside_the_range():
    service = FakeService()
    runtime = _runtime(service)
    notice, panels = handle_advance_clock(runtime, 6, "saved-thread")
    # Mar 1-2 sell 4 (1 left); Mar 3 receives 10 before selling; Mar 3-6 sell 8 (3 left).
    assert notice == (
        "Advanced from 2026-03-01 to 2026-03-07: sold 12 unit(s), "
        "0 unit(s) of demand unmet, received 1 order(s), 2 new supplier message(s)."
    )
    notice, panels = handle_advance_clock(runtime, 3, "saved-thread")
    # Mar 7 sells 2 (1 left), Mar 8 sells 1 with 1 unmet, Mar 9 sells 0 with 2 unmet.
    assert notice == (
        "Advanced from 2026-03-07 to 2026-03-10: sold 3 unit(s), "
        "3 unit(s) of demand unmet, received 0 order(s), 1 new supplier message(s)."
    )
    # Newest message first, with its own date and a human-readable type.
    assert panels[3][0] == ["2026-03-09", "NORTH", "Delay", "Delay notice from North Paper dated 2026-03-09."]
    assert [row[0] for row in panels[3]] == ["2026-03-09", "2026-03-06", "2026-03-03", "scenario"]
    inventory_row = panels[2][0]
    assert inventory_row[2] == 0
    assert inventory_row[7] == 3


def test_reset_and_clock_controls_are_not_bound_to_model_tools():
    service = InventoryService(object())
    tools = build_model_tools(service)
    names = {tool.name for tool in tools}
    assert len(names) == 13
    assert names.isdisjoint({"reset_scenario", "advance_clock", "receive_due"})
    _assert_human_controls_are_not_tools(tools)
    with pytest.raises(ValueError, match="Human-only controls"):
        _assert_human_controls_are_not_tools([SimpleNamespace(name="advance_clock")])


def test_gradio_app_builds_with_injected_runtime_without_credentials(monkeypatch):
    # Without a running loop, Gradio's safe_get_lock/safe_get_stop_event call
    # asyncio.new_event_loop(), which opens a Windows socketpair and can hang or fail
    # in restricted runners. Unbound asyncio primitives are enough to build the UI.
    # queueing imports safe_get_lock by name; routes resolves it via gradio.utils.
    monkeypatch.setattr("gradio.utils.safe_get_lock", asyncio.Lock)
    monkeypatch.setattr("gradio.utils.safe_get_stop_event", asyncio.Event)
    monkeypatch.setattr("gradio.queueing.safe_get_lock", asyncio.Lock)
    gradio_ui = __import__("gradio")
    app = build_gradio_app(_runtime())
    assert isinstance(app, gradio_ui.Blocks)
    assert app.title == "Inventory Agent — Exercise 6"
    browser_states = [block for block in app.blocks.values() if isinstance(block, gradio_ui.BrowserState)]
    assert len(browser_states) == 1
    assert not any(
        isinstance(block, gradio_ui.Textbox) and block.type == "password"
        for block in app.blocks.values()
    )
    labels = {getattr(block, "label", None) for block in app.blocks.values()}
    assert not any(label and ("key" in label.lower() or "password" in label.lower()) for label in labels)
    assert any(
        target[1] == "load"
        for dep in app.config["dependencies"]
        for target in dep.get("targets", [])
    )



def test_load_thread_restores_any_saved_conversation_and_validates_input():
    graph = FakeGraph([HumanMessage(content="Earlier question"), AIMessage(content="Earlier answer")])
    thread, history = load_thread(graph, "  inventory-budget-run-9  ")
    assert thread == "inventory-budget-run-9"
    assert history == [
        {"role": "user", "content": "Earlier question"},
        {"role": "assistant", "content": "Earlier answer"},
    ]
    assert graph.configs == [turn_config("inventory-budget-run-9")]
    for bad in ("", "   ", None, "x" * 201):
        with pytest.raises(ValueError):
            load_thread(graph, bad)


def test_new_chat_creates_a_fresh_thread_without_touching_the_database():
    service = FakeService()
    first, second = start_new_chat(), start_new_chat()
    assert first != second and first.startswith("inventory-ui-")
    assert first != new_thread_id(service.state())
    assert service.reset_calls == [] and service.advance_calls == []


def test_order_ids_are_shortened_for_display():
    service = FakeService()
    service.orders[0]["po_id"] = "0f8fad5b-d9cb-469f-a165-70867728950e"
    _, panels = handle_reset(_runtime(service), "consolidation")
    assert panels[1][0][0] == "0f8fad5b…"


def test_dashboard_layout_tabs_controls_and_collapsed_trace(monkeypatch):
    monkeypatch.setattr("gradio.utils.safe_get_lock", asyncio.Lock)
    monkeypatch.setattr("gradio.utils.safe_get_stop_event", asyncio.Event)
    monkeypatch.setattr("gradio.queueing.safe_get_lock", asyncio.Lock)
    gradio_ui = __import__("gradio")
    app = build_gradio_app(_runtime())
    blocks = list(app.blocks.values())
    tabs = [block.label for block in blocks if isinstance(block, gradio_ui.Tab)]
    assert tabs == ["Live Inventory", "Orders", "Supplier Inbox", "Agent Decisions"]
    accordions = [block for block in blocks if isinstance(block, gradio_ui.Accordion)]
    assert [(a.label, a.open) for a in accordions] == [("Under the Hood · Live Trace", False)]
    buttons = {block.value: block for block in blocks if isinstance(block, gradio_ui.Button)}
    assert set(buttons) == {"Advance Clock", "Reset", "Load", "New Chat", "Send"}
    assert buttons["Reset"].variant == "stop"
    assert buttons["Send"].variant == "primary"
    thread_box = next(b for b in blocks if isinstance(b, gradio_ui.Textbox) and b.label == "Thread ID")
    assert thread_box.value == "inventory-consolidation-run-initial"
    frames = {tuple(b.headers): b for b in blocks if isinstance(b, gradio_ui.Dataframe)}
    inventory_headers = next(h for h in frames if h[0] == "SKU")
    assert inventory_headers[-2:] == ("Sold yesterday", "Unmet demand")
    assert all(len(header) <= 14 for headers in frames for header in headers)
    assert len(frames) == 5  # four tabs plus the single trace table


def test_every_button_handler_returns_values_gradio_can_render(monkeypatch):
    """Run each click handler through Gradio's own postprocessing (catches bad return types)."""
    monkeypatch.setattr("gradio.utils.safe_get_lock", asyncio.Lock)
    monkeypatch.setattr("gradio.utils.safe_get_stop_event", asyncio.Event)
    monkeypatch.setattr("gradio.queueing.safe_get_lock", asyncio.Lock)
    gradio_ui = __import__("gradio")
    graph = FakeGraph([HumanMessage(content="Hi"), AIMessage(content="Hello")])
    app = build_gradio_app(_runtime(graph=graph))
    inputs = {
        "on_load": ["", "analysis"],
        "on_load_thread": ["inventory-consolidation-run-initial"],
        "on_new_chat": [],
        "on_reset": ["anomaly", "analysis"],
        "on_advance": [2, "inventory-consolidation-run-initial", "replenishment"],
    }
    seen = set()
    for block_fn in app.fns.values():
        name = getattr(block_fn.fn, "__name__", "")
        if name not in inputs:
            continue
        outputs = block_fn.fn(*inputs[name])
        outputs = list(outputs) if isinstance(outputs, tuple) else [outputs]
        assert len(outputs) == len(block_fn.outputs), name
        for component, value in zip(block_fn.outputs, outputs):
            if isinstance(value, dict) and value.get("__type__") == "update":
                value = value.get("value")
            if isinstance(component, gradio_ui.BrowserState):
                continue
            component.postprocess(value)
        seen.add(name)
    assert seen == set(inputs)


class StreamingGraph(FakeGraph):
    """Fake graph whose stream() answers one message and records the turn config."""

    def __init__(self):
        super().__init__()
        self.turns = []

    def stream(self, payload, config, stream_mode):
        self.turns.append((payload["messages"][0].content, config["configurable"]))
        yield {"agent": {"messages": [AIMessage(content="Pens are fine for now.")]}}


def test_send_button_and_enter_submit_the_message_then_clear_the_box(monkeypatch):
    monkeypatch.setattr("gradio.utils.safe_get_lock", asyncio.Lock)
    monkeypatch.setattr("gradio.utils.safe_get_stop_event", asyncio.Event)
    monkeypatch.setattr("gradio.queueing.safe_get_lock", asyncio.Lock)
    gradio_ui = __import__("gradio")
    graph = StreamingGraph()
    app = build_gradio_app(_runtime(graph=graph))
    blocks = list(app.blocks.values())
    prompt = next(b for b in blocks if isinstance(b, gradio_ui.Textbox) and b.label == "Message")
    send = next(b for b in blocks if isinstance(b, gradio_ui.Button) and b.value == "Send")
    # Single-row box (Enter submits rather than adding a newline) that can grow, with Send beside it.
    assert (prompt.lines, prompt.max_lines, prompt.scale, send.scale) == (1, 6, 5, 1)

    submit_fn = next(fn for fn in app.fns.values() if getattr(fn.fn, "__name__", "") == "on_submit")
    assert {(prompt._id, "submit"), (send._id, "click")} <= set(submit_fn.targets)
    assert submit_fn.inputs[0] is prompt

    thread = "inventory-consolidation-run-initial"
    updates = list(submit_fn.fn("  How many pens are left?  ", [], thread, "analysis"))
    history, trace, *rest = updates[-1]
    assert history == [{"role": "user", "content": "How many pens are left?"},
                       {"role": "assistant", "content": "Pens are fine for now."}]
    assert graph.turns == [("How many pens are left?",
                            {"thread_id": thread, "order_mode": "analysis", "scenario": "consolidation"})]
    assert rest[-2:] == [thread, thread]
    for component, value in zip(submit_fn.outputs, updates[-1]):
        if not isinstance(component, gradio_ui.BrowserState):
            component.postprocess(value)

    # The chained step after the turn clears the Message box.
    clear_fn = next(fn for fn in app.fns.values() if fn.outputs == [prompt] and not fn.inputs)
    assert clear_fn.fn() == ""


def test_reset_passes_an_optional_seed_and_validates_it():
    service = FakeService()
    runtime = _runtime(service)
    handle_reset(runtime, "injection")
    handle_reset(runtime, "injection", "analysis", 2111)
    handle_reset(runtime, "injection", "analysis", 2111.0)  # gr.Number may deliver a float
    assert service.seed_calls == [None, 2111, 2111]
    assert runtime["state"]["message_seed"] == 2111
    with pytest.raises(ValueError, match="whole number"):
        handle_reset(runtime, "injection", "analysis", 1.5)


def test_reset_control_row_has_a_seed_input(monkeypatch):
    monkeypatch.setattr("gradio.utils.safe_get_lock", asyncio.Lock)
    monkeypatch.setattr("gradio.utils.safe_get_stop_event", asyncio.Event)
    monkeypatch.setattr("gradio.queueing.safe_get_lock", asyncio.Lock)
    gradio_ui = __import__("gradio")
    app = build_gradio_app(_runtime())
    seed = next(b for b in app.blocks.values() if isinstance(b, gradio_ui.Number) and b.label == "Seed")
    assert seed.value == 20260301 and seed.precision == 0
    reset_fn = next(fn for fn in app.fns.values() if getattr(fn.fn, "__name__", "") == "on_reset")
    assert seed in reset_fn.inputs
