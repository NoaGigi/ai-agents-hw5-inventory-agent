"""Gradio interface for the shared, checkpointed inventory-agent runtime."""
from __future__ import annotations

import json
import uuid
from collections.abc import Iterator, Mapping
from datetime import date
from decimal import Decimal
from typing import Any

import gradio as gr
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from .agent_app import (
    GRAPH_RECURSION_LIMIT,
    _tool_error_message,
    initialize_runtime,
    thread_id_for_run,
)


SCENARIOS = ("disruption", "anomaly", "consolidation", "budget", "injection")
MODE_CHOICES = ("analysis", "replenishment")
DEMO_BUDGET_CAP = Decimal("20000.00")
ORDER_HEADERS = ("PO ID", "Supplier", "Status", "Due date", "Total cost")
INVENTORY_HEADERS = (
    "SKU", "Product", "On hand", "Reorder point", "Safety stock", "Incoming due dates",
    "Sold yesterday", "Unmet demand (simulated)",
)
MESSAGE_HEADERS = ("Simulated date (as-of)", "Supplier", "Message")
TRACE_HEADERS = ("Event", "Details")
DECISION_HEADERS = ("Date", "Decision", "Rationale", "Evidence")


def open_agent() -> dict[str, Any]:
    """Open the same Supabase service, tools, checkpoint pool and graph as the notebook."""
    runtime = initialize_runtime()
    _assert_human_controls_are_not_tools(runtime.get("tools", []))
    return runtime


def _assert_human_controls_are_not_tools(tools: list[Any]) -> None:
    names = {getattr(tool, "name", "") for tool in tools}
    forbidden = {"reset_scenario", "advance_clock", "receive_due", "execute_sql", "run_sql"}
    if names.intersection(forbidden):
        raise ValueError("Human-only controls and arbitrary SQL must never be bound to the model")


def new_thread_id(state: Mapping[str, Any] | None = None) -> str:
    """Return the run's stable checkpoint thread, or a fresh ID without a run state."""
    if state and state.get("scenario") and state.get("run_id"):
        return thread_id_for_run(dict(state))
    return f"inventory-ui-{uuid.uuid4()}"


def turn_config(
    thread_id: str,
    mode: str = "analysis",
    scenario: str | None = None,
) -> dict[str, Any]:
    """Build the same configurable graph request used for notebook turns."""
    if not thread_id:
        raise ValueError("An explicit checkpoint thread_id is required")
    if mode not in MODE_CHOICES:
        raise ValueError("mode must be 'analysis' or 'replenishment'")
    configurable: dict[str, Any] = {"thread_id": thread_id, "order_mode": mode}
    if scenario is not None:
        if scenario not in SCENARIOS:
            raise ValueError(f"Unknown scenario: {scenario}")
        configurable["scenario"] = scenario
    return {"configurable": configurable, "recursion_limit": GRAPH_RECURSION_LIMIT}


def run_turn(
    graph: Any,
    prompt: str,
    thread_id: str,
    mode: str = "analysis",
    scenario: str | None = None,
) -> Iterator[dict[str, Any]]:
    """Stream graph node updates for one message on the persistent notebook graph."""
    if not prompt or not prompt.strip():
        raise ValueError("Enter a message before submitting")
    config = turn_config(thread_id, mode, scenario)
    return graph.stream(
        {"messages": [HumanMessage(content=prompt.strip())]},
        config,
        stream_mode="updates",
    )


def _message_content(message: Any) -> str:
    content = getattr(message, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            part.get("text", "") if isinstance(part, dict) else str(part)
            for part in content
        )
    return str(content or "")


def conversation_from_state(graph: Any, thread_id: str) -> list[dict[str, str]]:
    """Load visible user/assistant turns from the Postgres-backed graph checkpoint."""
    snapshot = graph.get_state(turn_config(thread_id))
    values = snapshot.get("values", {}) if isinstance(snapshot, Mapping) else getattr(snapshot, "values", {})
    visible: list[dict[str, str]] = []
    for message in values.get("messages", []) or []:
        if isinstance(message, HumanMessage):
            role = "user"
            text = _message_content(message)
        elif isinstance(message, AIMessage):
            role = "assistant"
            text = _message_content(message)
        elif isinstance(message, ToolMessage):
            role = "assistant"
            text = f"Tool result ({getattr(message, 'name', 'tool')}): {_message_content(message)}"
        else:
            continue
        if text:
            visible.append({"role": role, "content": text})
    return visible


def _read_rows(runtime: Mapping[str, Any], query: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
    """Execute a fixed, read-only dashboard query through the existing DB pool."""
    pool = runtime.get("checkpoint_pool")
    if pool is None:
        return []
    with pool.connection(timeout=15) as connection:
        result = connection.execute(query, params)
        return [dict(row) for row in result.fetchall()]


def _decision_rows(runtime: Mapping[str, Any], run_id: str) -> list[list[Any]]:
    try:
        rows = _read_rows(
            runtime,
            "SELECT decided_at, decision, rationale, evidence "
            "FROM inventory.agent_decisions WHERE run_id = %s::uuid "
            "ORDER BY decision_id DESC LIMIT 100",
            (run_id,),
        )
        return [
            [row["decided_at"], row["decision"], row["rationale"], json.dumps(row["evidence"], ensure_ascii=False, default=str)]
            for row in rows
        ]
    except Exception as exc:
        return [["Unavailable", "", f"Decision log read failed ({type(exc).__name__}).", ""]]


def dashboard_snapshot(
    runtime: Mapping[str, Any], thread_id: str, mode: str = "analysis"
) -> tuple[str, list[list[Any]], list[list[Any]], list[list[Any]], list[list[Any]]]:
    """Create status, current-run orders, stock, message and decision views."""
    service = runtime["service"]
    state = service.state()
    orders = service._run_orders()
    run_id = str(state["run_id"])
    currency = str(state.get("currency", "USD"))
    cap = Decimal(str(state.get("budget", DEMO_BUDGET_CAP)))
    reserved = Decimal(str(state.get("budget_reserved", "0")))
    left = cap - reserved
    status = (
        f"**Simulated Date:** {state['simulated_date']}　|　"
        f"**Budget Left:** ${left:,.2f} / ${DEMO_BUDGET_CAP:,.2f} {currency}　|　"
        f"**Active Thread ID:** `{thread_id}`　|　**Mode:** `{mode}`"
    )
    order_rows = [
        [row.get("po_id", ""), row.get("supplier_code", ""), row.get("status", ""),
         row.get("due_on", ""), f"${Decimal(str(row.get('total', '0'))):,.2f}"]
        for row in orders
    ]

    offers_by_sku: dict[str, list[dict[str, Any]]] = {}
    for supplier in state.get("suppliers", []) or []:
        for offer in supplier.get("offers", []) or []:
            offers_by_sku.setdefault(offer["sku"], []).append(offer)
    incoming: dict[str, set[str]] = {}
    for order in orders:
        if order.get("status") != "sent":
            continue
        due = str(order.get("due_on", ""))
        for line in order.get("lines", []) or []:
            incoming.setdefault(line["sku"], set()).add(due)

    inventory_rows: list[list[Any]] = []
    active = set(state.get("active_skus", []))
    for product in state.get("products", []) or []:
        if product.get("sku") not in active:
            continue
        sku = product["sku"]
        sales = list(product.get("daily_sales", []) or [])
        # History runs through yesterday (today is not yet sold), so the last 90 rows are
        # the same 90-day window estimate_demand uses.
        daily = [int(row.get("units", 0)) for row in sales][-90:]
        average = Decimal(sum(daily)) / Decimal(90)
        offers = offers_by_sku.get(sku, [])
        lead_days = min((int(item["lead_time_days"]) for item in offers), default=0)
        safety = int(product.get("safety_stock", 0))
        reorder = (average * lead_days + Decimal(safety)).quantize(Decimal("0.01"))
        last = sales[-1] if sales else {}
        sold_yesterday = f"{int(last.get('units', 0))} ({last.get('date', '—')})" if last else "—"
        unmet = sum(int(row.get("unmet_demand", 0) or 0) for row in sales)
        inventory_rows.append([
            sku, product.get("name", ""), int(product.get("on_hand", 0)), str(reorder), safety,
            ", ".join(sorted(incoming.get(sku, set()))) or "—", sold_yesterday, unmet,
        ])

    message_rows = [
        [state["simulated_date"], row.get("supplier", ""), row.get("message", "")]
        for row in state.get("supplier_messages", []) or []
    ]
    return status, order_rows, inventory_rows, message_rows, _decision_rows(runtime, run_id)


def restore_browser_session(
    graph: Any,
    service: Any,
    browser_thread_id: str | None,
    mode: str = "analysis",
) -> tuple[str, list[dict[str, str]]]:
    """Restore BrowserState's checkpoint, or select the latest run's stable thread."""
    thread_id = str(browser_thread_id).strip() if browser_thread_id else ""
    if not thread_id:
        thread_id = new_thread_id(service.state())
    return thread_id, conversation_from_state(graph, thread_id)


def handle_reset(
    runtime: dict[str, Any], scenario: str, mode: str = "analysis"
) -> tuple[str, tuple[str, list[list[Any]], list[list[Any]], list[list[Any]], list[list[Any]]]]:
    """Human-only scenario reset; controls do not enter the model tool list."""
    if scenario not in SCENARIOS:
        raise ValueError(f"Unknown scenario: {scenario}")
    runtime["service"].reset_scenario(scenario)
    state = runtime["service"].state()
    runtime["state"] = state
    thread_id = new_thread_id(state)
    _assert_human_controls_are_not_tools(runtime.get("tools", []))
    return thread_id, dashboard_snapshot(runtime, thread_id, mode)


def handle_advance_clock(
    runtime: dict[str, Any], days: int | float | None, thread_id: str, mode: str = "analysis"
) -> tuple[str, tuple[str, list[list[Any]], list[list[Any]], list[list[Any]], list[list[Any]]]]:
    """Human-only clock advancement: each passed day receives deliveries, then sells.

    The database sells the days from the old date up to the day before the new date;
    receive_due then takes in deliveries due on the new date (before its sales).
    """
    if isinstance(days, bool) or not isinstance(days, (int, float)) or not float(days).is_integer() or days < 1:
        raise ValueError("days must be an integer of at least 1")
    if days > 90:
        raise ValueError("days cannot exceed 90")
    service = runtime["service"]
    before = service.state()
    old_date = str(before["simulated_date"])
    received_before = _received_order_ids(service)
    new_date = service.advance_clock(int(days))
    service.receive_due()
    state = service.state()
    runtime["state"] = state
    received = len(_received_order_ids(service) - received_before)
    sold, unmet = _sales_between(state, old_date, str(new_date))
    _assert_human_controls_are_not_tools(runtime.get("tools", []))
    message = (
        f"Advanced from {old_date} to {new_date}: sold {sold} unit(s), "
        f"{unmet} unit(s) of demand unmet, received {received} order(s)."
    )
    return message, dashboard_snapshot(runtime, thread_id, mode)


def _received_order_ids(service: Any) -> set[str]:
    return {str(order.get("po_id")) for order in service._run_orders() if order.get("status") == "received"}


def _sales_between(state: Mapping[str, Any], start: str, end: str) -> tuple[int, int]:
    """Total sold and unmet units for simulated days start <= date < end (ISO dates)."""
    sold = unmet = 0
    for product in state.get("products", []) or []:
        for row in product.get("daily_sales", []) or []:
            if start <= str(row.get("date", "")) < end:
                sold += int(row.get("units", 0) or 0)
                unmet += int(row.get("unmet_demand", 0) or 0)
    return sold, unmet


def _event_trace(update: Mapping[str, Any]) -> list[list[str]]:
    rows: list[list[str]] = []
    for node_name, payload in update.items():
        for message in payload.get("messages", []) or []:
            if isinstance(message, AIMessage):
                for call in getattr(message, "tool_calls", []) or []:
                    rows.append([
                        "Tool call",
                        f"{call.get('name', 'tool')} — {json.dumps(call.get('args', {}), ensure_ascii=False, default=str)}",
                    ])
                content = _message_content(message)
                if content:
                    rows.append([f"Agent ({node_name})", content])
            elif isinstance(message, ToolMessage):
                content = _message_content(message)
                rows.append([f"Tool result: {getattr(message, 'name', 'tool')}", content[:500]])
    return rows


def build_gradio_app(runtime: dict[str, Any] | None = None) -> gr.Blocks:
    """Build the Gradio dashboard over a supplied or newly opened agent runtime."""
    runtime = runtime or open_agent()
    _assert_human_controls_are_not_tools(runtime.get("tools", []))
    initial = runtime.get("state") or runtime["service"].state()
    initial_thread_id = new_thread_id(initial)
    runtime["state"] = initial

    with gr.Blocks(title="Inventory Agent — Exercise 6") as demo:
        browser_thread = gr.BrowserState(default_value="", storage_key="inventory-agent-ex6-thread")
        gr.Markdown("# Inventory Agent · Simulation Console")
        status = gr.Markdown("Loading simulation state…")
        with gr.Row():
            mode = gr.Radio(choices=list(MODE_CHOICES), value="analysis", label="Mode")
            scenario = gr.Dropdown(choices=list(SCENARIOS), value=initial["scenario"], label="Reset scenario")
            reset_button = gr.Button("Reset Scenario", variant="stop")
            days = gr.Number(
                value=1, label="Days (each day: deliveries arrive, then sales)",
                minimum=1, maximum=90, precision=0, step=1,
            )
            advance_button = gr.Button("Advance Clock")
        notice = gr.Markdown(visible=False)
        with gr.Row():
            with gr.Column(scale=3):
                chat = gr.Chatbot(label="Conversation", height=480, buttons=["copy_all"])
                prompt = gr.Textbox(label="Message", placeholder="Ask about inventory, suppliers, or request replenishment…", lines=2)
            with gr.Column(scale=2):
                orders = gr.Dataframe(headers=list(ORDER_HEADERS), datatype=["str"] * len(ORDER_HEADERS), label="Current Run Orders", interactive=False, wrap=True)
                inventory = gr.Dataframe(headers=list(INVENTORY_HEADERS), datatype=["str"] * len(INVENTORY_HEADERS), label="Live Inventory", interactive=False, wrap=True)
                supplier_messages = gr.Dataframe(headers=list(MESSAGE_HEADERS), datatype=["str"] * len(MESSAGE_HEADERS), label="Supplier Messages Inbox", interactive=False, wrap=True)
        with gr.Accordion("Under the Hood · Live Trace", open=True):
            trace = gr.Dataframe(headers=list(TRACE_HEADERS), datatype=["str", "str"], label="Tool calls and results", interactive=False, wrap=True)
            decisions = gr.Dataframe(headers=list(DECISION_HEADERS), datatype=["str"] * len(DECISION_HEADERS), label="Logged agent decisions", interactive=False, wrap=True)

        panels = [status, orders, inventory, supplier_messages, decisions]

        def on_load(saved_thread: str | None, selected_mode: str):
            thread_id, history = restore_browser_session(runtime["graph"], runtime["service"], saved_thread, selected_mode)
            runtime["state"] = runtime["service"].state()
            dashboard = dashboard_snapshot(runtime, thread_id, selected_mode)
            return thread_id, history, *dashboard

        demo.load(on_load, inputs=[browser_thread, mode], outputs=[browser_thread, chat, *panels])

        def on_mode_change(selected_mode: str, active_thread: str | None):
            thread = active_thread or initial_thread_id
            current = dashboard_snapshot(runtime, thread, selected_mode)
            return current[0]

        mode.change(on_mode_change, inputs=[mode, browser_thread], outputs=[status])

        def on_reset(selected_scenario: str, selected_mode: str):
            thread, dashboard = handle_reset(runtime, selected_scenario, selected_mode)
            return thread, [], [], *dashboard, {
                "value": f"Scenario reset to **{selected_scenario}**.", "visible": True
            }

        reset_button.click(
            on_reset,
            inputs=[scenario, mode],
            outputs=[browser_thread, chat, trace, *panels, notice],
        )

        def on_advance(day_count: int | float | None, active_thread: str | None, selected_mode: str):
            thread = active_thread or initial_thread_id
            message, dashboard = handle_advance_clock(runtime, day_count, thread, selected_mode)
            return thread, *dashboard, {"value": message, "visible": True}

        advance_button.click(
            on_advance,
            inputs=[days, browser_thread, mode],
            outputs=[browser_thread, *panels, notice],
        )

        def on_submit(user_text: str, history: list[dict[str, str]] | None, active_thread: str | None, selected_mode: str):
            history = list(history or [])
            prompt_text = (user_text or "").strip()
            if not prompt_text:
                yield history, [], *dashboard_snapshot(runtime, active_thread or initial_thread_id, selected_mode), active_thread or initial_thread_id
                return
            thread = active_thread or new_thread_id(runtime["service"].state())
            state = runtime["service"].state()
            runtime["state"] = state
            current_scenario = str(state["scenario"])
            history.append({"role": "user", "content": prompt_text})
            trace_rows: list[list[str]] = []
            try:
                for update in run_turn(runtime["graph"], prompt_text, thread, selected_mode, current_scenario):
                    trace_rows.extend(_event_trace(update))
                    for payload in update.values():
                        for message in payload.get("messages", []) or []:
                            if isinstance(message, AIMessage):
                                text = _message_content(message)
                                if text:
                                    history.append({"role": "assistant", "content": text})
                    dashboard = dashboard_snapshot(runtime, thread, selected_mode)
                    yield history, trace_rows, *dashboard, thread
            except Exception as exc:
                history.append({"role": "assistant", "content": _tool_error_message(exc)})
                dashboard = dashboard_snapshot(runtime, thread, selected_mode)
                trace_rows.append(["Graph error", f"{type(exc).__name__}: {str(exc)[:400]}"])
                yield history, trace_rows, *dashboard, thread

        prompt.submit(
            on_submit,
            inputs=[prompt, chat, browser_thread, mode],
            outputs=[chat, trace, *panels, browser_thread],
        ).then(lambda: "", outputs=[prompt])

    return demo


def launch_gradio_app(
    runtime: dict[str, Any] | None = None,
    *,
    share: bool = False,
    **launch_kwargs: Any,
) -> Any:
    """Open and launch the dashboard; credentials are never UI inputs."""
    app = build_gradio_app(runtime)
    return app.launch(share=share, **launch_kwargs)
