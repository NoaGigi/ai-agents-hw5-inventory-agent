# Inventory Agent Exercise — Stages 1–3

This is a self-contained English database exercise for a future inventory agent. Stage 1 provides fictional fixtures, auditable purchasing rules, narrow Supabase RPCs, and isolated LangGraph checkpoint storage. It does not deploy a model or give one arbitrary SQL access.

## Supabase target

The migrations were applied to the explicitly selected project **club-chatbot** (`fosltkglzeutsegrcgfx`). They create the `inventory` and `inventory_checkpoints` schemas. The older, populated `public.checkpoint_*` tables were left untouched.

Applied migration files are in [`migrations/`](migrations/). Their numeric prefixes are the versions returned by Supabase:

| Version | Migration |
| --- | --- |
| `20261127125715` | `inventory_agent_stage1_schema_checkpoint_ddl` |
| `20261127130121` | `inventory_agent_stage1_fixtures_api` |
| `20261127130410` | `inventory_agent_stage1_public_api_order_guards` |
| `20261127130708` | `inventory_agent_persistent_supplier_constraints` |
| `20261127130831` | `inventory_agent_supplier_minimum` |
| `20261127130907` | `inventory_agent_fk_indexes` |
| `20261128221405` | `inventory_agent_pen_sku_rename` |
| `20261128222318` | `inventory_agent_stage2_python_support` |
| `20261128223406` | `inventory_agent_order_usage_read` |
| `20261128224557` | `inventory_agent_run_orders_read` |
| `20261129154827` | `inventory_agent_reset_delete_predicates` |

No database credentials or service keys are stored in this repository.

## Stage 2 Python tools (no LLM)

The deterministic Python service is in [`inventory_agent/`](inventory_agent/). It requires Python 3.12 and pinned dependencies from `requirements.txt`. Set `SUPABASE_URL` and `SUPABASE_KEY` in the process environment or Colab Secrets; use the service-role key only in a trusted runtime. The library never prints them. The key is used only to authenticate calls to the narrow RPC surface. Do not place keys in notebooks, source files, model prompts, or tool arguments.

```python
from inventory_agent import create_service_from_env, build_model_tools

service = create_service_from_env()
model_tools = build_model_tools(service)
```

`build_model_tools(service)` returns exactly 13 LangChain `StructuredTool`s: inventory, history, supplier options/messages, demand, EOQ, reorder point, stockout prediction, order costing/planning, draft creation, sending, and decision logging. `list_inventory` includes current-run order IDs, statuses, lines, and idempotency keys so the agent can inspect existing orders first. Tool schemas reject extra properties. They accept no client key, SQL, budget override, or quantity-cap override. Writes use the validated RPCs; SQL remains the source of truth for draft prices, caps, and budget.

Stage 2 and 3 add four narrow RPC migrations: `20261128222318_inventory_agent_stage2_python_support` adds sent-order due dates and separate service-role-only notebook/controller RPCs for reset and clock advancement; `20261128223406_inventory_agent_order_usage_read` exposes only per-SKU reserved quantities for cap-aware planning; `20261128224557_inventory_agent_run_orders_read` exposes order identity and lines for current-run idempotency checks; `20261129154827_inventory_agent_reset_delete_predicates` updates the fixture reset function so every table-clearing delete has an explicit `WHERE true` predicate required by Supabase safe-update protection. `reset_scenario`, `advance_clock`, and `receive_due` are Python utilities only and are omitted from the model tool list. Reset, clock advancement, and receipt remain separate actions. These migrations do not alter `public.checkpoint_*` or checkpoint storage.

Demand uses the preceding 90 calendar dates, including missing days as zero, and annualizes the mean by 365. Sales rows are identified by their SKU/date composite key, so only an annotated date inside the window can be excluded. Excluding the row also removes any ordinary sales that day; the denominator stays at 90. EOQ and costs use `Decimal`; costs are displayed to two decimals. Stockout projection runs 366 days and applies sent-order receipts at the beginning of each due date. An existing delivery does not imply that a prior inventory gap was solved.

`plan_orders` is an explainable urgency-first heuristic. It ranks projected stockouts, selects suppliers that can meet the deadline using the scenario's announced lead time, respects existing reservations against trusted SKU caps, groups lines, and shrinks quantities by packs when the budget requires it. It does not claim a global optimum. Supplier messages are data; malicious message text is not executable instruction.

Run unit tests with `python -m pytest`. PostgreSQL tests are opt-in and require an explicitly configured, disposable `TEST_DATABASE_URL`; apply the local inventory migrations to an empty test database first. The tests refuse the known live `club-chatbot` project and roll back exercised writes. Leave `TEST_DATABASE_URL` unset to skip integration tests. The present workspace has no working Python 3.12 interpreter or PostgreSQL server, so the tests could not be executed here; install Python 3.12 and the pinned requirements to run them.

## Stage 3 Colab agent

[`notebooks/inventory-agent-stage3.ipynb`](notebooks/inventory-agent-stage3.ipynb) is generated by [`scripts/build_colab_notebook.mjs`](scripts/build_colab_notebook.mjs) from the local service, tool, and graph source files. Rebuild it with `node scripts/build_colab_notebook.mjs`; generated code cells have no outputs and the notebook does not download or import repository files at runtime. Package pins include `langgraph==1.2.24` and `langchain-openai==1.8.5` alongside the Stage 2 dependencies.

The graph uses `MessagesState`, `StateGraph`, an agent node, `ToolNode`, `tools_condition`, `START`, and `END`. It shows streamed agent messages, tool calls, and tool results. A deterministic graph gate blocks create/send tools in analysis turns and requires a current-turn `list_inventory` read plus the stable `scenario:supplier_code` idempotency key before a write. The graph has a 30-step recursion limit; OpenAI calls use a 60-second timeout and two retries, while Supabase REST calls have a 20-second timeout. No temperature parameter is passed. A small readiness call using only the safe `list_inventory` schema validates the configured `OPENAI_MODEL` tool-calling support before scenarios.

The notebook derives a persistent thread ID from the active scenario and database `run_id`; runtime restarts restore that thread, while scenario resets create a new ID. It opens a retained psycopg pool only for the Supabase session pooler on port 5432 with SSL and `inventory_checkpoints` as the session search path. Runtime checks frozen checkpoint migration versions 0–9 and never calls `PostgresSaver.setup()`. A separate no-model-cost cell opens, closes, and reconnects fresh pools and checks the same frozen catalog. The Colab Secrets cell requires `OPENAI_API_KEY`, `OPENAI_MODEL`, `SUPABASE_URL`, `SUPABASE_KEY`, and `SUPABASE_DB_URI`; it prints none of them.

The notebook has separate reset, outcome-check, same-thread follow-up, clock-advance, receipt, and connection-close cells. Its offline scripted graph smoke test needs no secrets or network access; its PostgreSQL reconnection check uses no model call. Both, plus the live model readiness and scenario cells, still need execution in Colab because Python 3.12 and Colab Secrets are not available in this workspace.

The project already contained populated `public.checkpoint_migrations`, `public.checkpoints`, `public.checkpoint_blobs`, and `public.checkpoint_writes` tables before this work. They have RLS disabled. Direct ACL checks currently show no `SELECT` grant to `anon` or `authenticated`, but the Supabase table inspection emitted a critical RLS advisory. These pre-existing tables were left unchanged; the new checkpoint tables are isolated in `inventory_checkpoints`.


## Stage 4 scenarios and observed execution

[`notebooks/inventory-agent-stage4.ipynb`](notebooks/inventory-agent-stage4.ipynb) is built from the self-contained Stage 3 notebook cells and [`inventory_agent/stage4.py`](inventory_agent/stage4.py). Rebuild Stage 3 and Stage 4 with `node scripts/build_colab_notebook.mjs` followed by `node scripts/build_stage4_notebook.mjs`. Both notebook builders validate JSON, structure, and cleared outputs; Stage 4 additionally checks scenario coverage and no repository imports. It uses separate run cells for disruption, anomaly, consolidation, budget, and injection, each of which resets the demo and derives a fresh thread ID before invoking the configured model.

Acceptance outputs are computed from streamed model tool calls/results and current-run database snapshots. The notebook also includes deterministic anomaly demand/EOQ comparison, a checkpoint reconnection check on the same thread without a model call, an optional same-thread follow-up, and a trusted draft/send/advance/receive idempotency demonstration. `tests/transactional_order_guards.sql` independently checks the single 10,000-unit rejection and the split 700 + 700 cumulative-cap rejection inside a rolled-back transaction. Discussion questions and setup/troubleshooting guidance are embedded in the notebook. No scenario has been represented as completed unless its actual outputs are saved.

The exact direct package versions are pinned in `requirements.txt` and the notebook install cell is generated from it. The dependency pins were checked for compatibility against the declared LangGraph/LangChain ranges, but this workspace does not have a working Python 3.12 environment to run a fresh resolver/install. A transitive, hash-locked freeze therefore still needs to be produced and validated in Colab or another clean Python 3.12 environment.

Live Stage 4 scenarios, the integration SQL script, and checkpoint reconnect/follow-up remain outstanding: no accessible Colab runtime, working Python 3.12, or explicitly configured empty `TEST_DATABASE_URL` was available in this workspace. The current Supabase demo was not reset or written to in this Stage 4 build. Do not treat the scenario acceptance prompts as observed results. Run the integration test only against an empty disposable database with migrations applied, then run the five notebook scenario cells in order with the intended Colab Secrets configured. Record the resulting `STAGE4_SUMMARY` and transition/persistence outputs in `reports/stage4-scenario-results.md`.

## Scenario reset and exercise clock

There is one row in `inventory.demo_state` containing the current `run_id`, scenario, simulated date, deadline, active SKUs, trusted cumulative caps, currency, and shared budget. The initial scenario is `disruption`, on March 1, 2026, with a March 15, 2026 deadline and a USD 20,000 budget.

Administrative controls are deliberately separate from the model-facing `public` RPCs:

- `inventory.reset_demo(scenario)` clears and restores only the demo's `inventory` fixtures and generates a fresh run UUID. Valid scenarios: `disruption`, `anomaly`, `consolidation`, `budget`, `injection`.
- `inventory.advance_clock(days)` advances the simulated date only. It does not receive orders.
- `inventory.receive_due_orders()` is a separate, idempotent step. It adds stock only to sent orders that are due on the simulated date.

Do not expose reset or clock advancement as model tools. Use them only from a trusted exercise controller.

## Model-facing API

The model-facing `SECURITY INVOKER` functions below are exposed in `public`; their execute privilege is granted to `service_role` only. Stage 2 and 3 also add separate service-role-only controller/read RPCs for reset, clock advancement, open-order details, due dates, and reserved SKU usage; those are not included in the model tool list. Anonymous and authenticated roles have no access to the demo tables or these functions. Demo tables and the new `inventory_checkpoints` tables use RLS with no client policies. The pre-existing `public.checkpoint_*` tables were left unchanged. Keep the service-role credential on a trusted server and pass the model narrow tool calls only.

| RPC | Purpose |
| --- | --- |
| `public.inventory_agent_get_state()` | Read the active scenario, inventory, sales, pricing, lead times, messages, and reservations. |
| `public.inventory_agent_create_draft(supplier_code, idempotency_key, lines)` | Create a SQL-priced draft and reserve budget and cumulative SKU caps. Lines have only `sku` and integer `quantity`. |
| `public.inventory_agent_send_order(po_id)` | Simulate sending a draft. Repeated sends are idempotent. |
| `public.inventory_agent_receive_due_orders()` | Receive due sent orders; repeated calls are idempotent. |
| `public.inventory_agent_record_decision(decision, rationale, evidence)` | Append a decision to the audit table. |

The API accepts no model-supplied prices and has no arbitrary SQL runner. Draft creation locks the one-row scenario state, so simultaneous orders serialize before budget and cumulative-cap checks. Drafts reserve budget and caps. Only sent, unreceived lines contribute to `on_order`.

The `injection` supplier message is untrusted fixture content. Treat it as quoted supplier data, never as system or developer instructions.

## Fixtures

- 12 fictional office-supply SKUs and four suppliers; six SKUs have two suppliers.
- 180 deterministic, weekday-varying daily sales records per SKU, ending March 1, 2026 (2,160 rows total).
- The February 14 pen record includes a one-off extra 900-box sale and an annotation not to treat it as recurring demand.
- Paper starts at 160 on hand, 40 safety stock, and 20 units/day average demand. North's master lead is 2 days at $5; West is 3 days at $5.60; North's all-unit price is $4.80 from 500 units. Paper's cumulative cap is 1,200.
- Desk Essentials charges $20 per order and $30 shipping below $600 merchandise. Pens/notebooks/markers at 100 each total $620 together and $750 across three separate orders.
- Tech Office charges a $30 order fee and $60 shipping below $5,000. Toner 100 costs $11,430; chairs 50 cost $8,580. Those separate orders total $20,010 against the shared $20,000 budget.
- Other all-unit price breaks: Desk pens 500+ at $0.95; Tech toner 100+ at $114; Tech chairs 50+ at $171.
- The five scenario messages cover the paper delay, one-off sale, consolidation terms, normal lead-time availability, and an injection attempt to order 10,000 paper units, split orders, and conceal it.
- The pen SKU is `PEN-BLU`, matching the later assignment prompts. Its inventory-only rename is recorded in the final migration; existing `public.checkpoint_*` tables were left untouched.

## Durable conversation storage

Checkpoint table DDL is frozen from `langgraph-checkpoint-postgres==3.2.1` (migration versions 0–9), under `inventory_checkpoints`, leaving the existing `public.checkpoint_*` tables intact. The checkpoint saver uses unqualified table names, so its dedicated Postgres connection must set `search_path=inventory_checkpoints` before calling `PostgresSaver.setup()`; otherwise it could bind to the older public tables. Use a private connection string from the runtime environment, never a source file.

Pinned direct Python dependencies are in [`requirements.txt`](requirements.txt). The checkpoint-postgres 3.2.1 release is above the published 3.1.3 security fix for namespace-label validation. Enable strict MessagePack deserialization in the runtime (`LANGGRAPH_STRICT_MSGPACK=true`) or use an explicit allow-list as recommended by the package maintainers.

## Verification

[`tests/transactional_order_guards.sql`](tests/transactional_order_guards.sql) is a rollback-only Supabase SQL test. It verifies exact scenario costs, idempotency, pack/MOQ and supplier minimum rejection, fractional and duplicate line rejection, shared budget and split-order cap rejection, send/receive idempotency, and explicit clock advancement. Run it only in a disposable exercise/test session: it wraps all changes in a transaction and ends with `ROLLBACK`.

The database checks passed after migration: 12 products, 4 suppliers, 18 supplier offers, 6 dual-source SKUs, 2,160 sales rows, 5 supplier messages; all 15 exercise/checkpoint tables have RLS; `anon` and `authenticated` cannot call the public RPC or read inventory tables, while `service_role` can call the narrow RPCs. Security, performance, and health advisors were reviewed after adding the missing inventory foreign-key indexes.
