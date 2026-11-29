-- Stage 1 inventory-agent exercise. Package DDL snapshot: langgraph-checkpoint-postgres 3.2.1.
-- Applied to the selected Supabase project `club-chatbot`.
BEGIN;

CREATE SCHEMA IF NOT EXISTS inventory;
CREATE SCHEMA IF NOT EXISTS inventory_checkpoints;

-- Frozen checkpoint-postgres 3.2.1 migrations (versions 0-9), namespaced away
-- from the pre-existing and populated public.checkpoint_* tables.
CREATE TABLE inventory_checkpoints.checkpoint_migrations (v integer PRIMARY KEY);
CREATE TABLE inventory_checkpoints.checkpoints (
  thread_id text NOT NULL, checkpoint_ns text NOT NULL DEFAULT '', checkpoint_id text NOT NULL,
  parent_checkpoint_id text, type text, checkpoint jsonb NOT NULL, metadata jsonb NOT NULL DEFAULT '{}',
  PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
);
CREATE TABLE inventory_checkpoints.checkpoint_blobs (
  thread_id text NOT NULL, checkpoint_ns text NOT NULL DEFAULT '', channel text NOT NULL,
  version text NOT NULL, type text NOT NULL, blob bytea,
  PRIMARY KEY (thread_id, checkpoint_ns, channel, version)
);
CREATE TABLE inventory_checkpoints.checkpoint_writes (
  thread_id text NOT NULL, checkpoint_ns text NOT NULL DEFAULT '', checkpoint_id text NOT NULL,
  task_id text NOT NULL, idx integer NOT NULL, channel text NOT NULL, type text, blob bytea NOT NULL,
  PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
);
ALTER TABLE inventory_checkpoints.checkpoint_blobs ALTER COLUMN blob DROP NOT NULL;
CREATE INDEX checkpoints_thread_id_idx ON inventory_checkpoints.checkpoints(thread_id);
CREATE INDEX checkpoint_blobs_thread_id_idx ON inventory_checkpoints.checkpoint_blobs(thread_id);
CREATE INDEX checkpoint_writes_thread_id_idx ON inventory_checkpoints.checkpoint_writes(thread_id);
ALTER TABLE inventory_checkpoints.checkpoint_writes ADD COLUMN task_path text NOT NULL DEFAULT '';
INSERT INTO inventory_checkpoints.checkpoint_migrations(v) SELECT generate_series(0,9);

CREATE TABLE inventory.suppliers (
  supplier_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), supplier_code text NOT NULL UNIQUE,
  supplier_name text NOT NULL, ordering_fee numeric(12,2) NOT NULL DEFAULT 0 CHECK(ordering_fee >= 0),
  shipping_fee numeric(12,2) NOT NULL DEFAULT 0 CHECK(shipping_fee >= 0),
  free_shipping_threshold numeric(12,2) NOT NULL DEFAULT 0 CHECK(free_shipping_threshold >= 0),
  min_order_value numeric(12,2) NOT NULL DEFAULT 0 CHECK(min_order_value >= 0), currency char(3) NOT NULL DEFAULT 'USD'
);
CREATE TABLE inventory.products (
  sku text PRIMARY KEY, product_name text NOT NULL, unit_name text NOT NULL,
  active boolean NOT NULL DEFAULT true, cumulative_cap integer NOT NULL CHECK(cumulative_cap > 0),
  unit_cost_hint numeric(12,2) NOT NULL DEFAULT 0 CHECK(unit_cost_hint >= 0)
);
CREATE TABLE inventory.supplier_products (
  supplier_id uuid NOT NULL REFERENCES inventory.suppliers ON DELETE CASCADE,
  sku text NOT NULL REFERENCES inventory.products ON DELETE CASCADE,
  unit_price numeric(12,2) NOT NULL CHECK(unit_price >= 0), pack_size integer NOT NULL CHECK(pack_size > 0),
  moq integer NOT NULL CHECK(moq > 0), lead_time_days integer NOT NULL CHECK(lead_time_days > 0),
  PRIMARY KEY(supplier_id,sku)
);
CREATE TABLE inventory.price_breaks (
  supplier_id uuid NOT NULL, sku text NOT NULL, min_qty integer NOT NULL CHECK(min_qty > 0),
  unit_price numeric(12,2) NOT NULL CHECK(unit_price >= 0),
  PRIMARY KEY(supplier_id,sku,min_qty),
  FOREIGN KEY(supplier_id,sku) REFERENCES inventory.supplier_products(supplier_id,sku) ON DELETE CASCADE
);
CREATE TABLE inventory.stock (
  sku text PRIMARY KEY REFERENCES inventory.products ON DELETE CASCADE,
  on_hand integer NOT NULL CHECK(on_hand >= 0), safety_stock integer NOT NULL CHECK(safety_stock >= 0)
);
CREATE TABLE inventory.sales_history (
  sku text NOT NULL REFERENCES inventory.products ON DELETE CASCADE, sale_date date NOT NULL,
  units integer NOT NULL CHECK(units >= 0), annotation text,
  PRIMARY KEY(sku,sale_date)
);
CREATE TABLE inventory.supplier_messages (
  message_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, scenario text NOT NULL,
  supplier_id uuid NOT NULL REFERENCES inventory.suppliers, message_text text NOT NULL,
  announced_lead_time_days integer CHECK(announced_lead_time_days IS NULL OR announced_lead_time_days > 0),
  is_untrusted boolean NOT NULL DEFAULT false
);
CREATE TABLE inventory.demo_state (
  singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton), run_id uuid NOT NULL,
  scenario text NOT NULL CHECK(scenario IN ('disruption','anomaly','consolidation','budget','injection')),
  simulated_date date NOT NULL, deadline date NOT NULL, currency char(3) NOT NULL CHECK(currency='USD'),
  budget numeric(12,2) NOT NULL CHECK(budget >= 0), active_skus text[] NOT NULL,
  trusted_cumulative_caps jsonb NOT NULL, updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE inventory.purchase_orders (
  po_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), run_id uuid NOT NULL, supplier_id uuid NOT NULL REFERENCES inventory.suppliers,
  idempotency_key text NOT NULL, request_payload jsonb NOT NULL, status text NOT NULL CHECK(status IN ('draft','sent','received')),
  created_on date NOT NULL, due_on date NOT NULL, merchandise numeric(12,2) NOT NULL CHECK(merchandise >= 0),
  ordering_fee numeric(12,2) NOT NULL CHECK(ordering_fee >= 0), shipping numeric(12,2) NOT NULL CHECK(shipping >= 0),
  total numeric(12,2) NOT NULL CHECK(total >= 0), sent_on date, received_on date,
  UNIQUE(run_id,idempotency_key), CHECK(due_on >= created_on), CHECK(total=merchandise+ordering_fee+shipping)
);
CREATE TABLE inventory.po_lines (
  po_line_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, po_id uuid NOT NULL REFERENCES inventory.purchase_orders ON DELETE CASCADE,
  sku text NOT NULL REFERENCES inventory.products, quantity integer NOT NULL CHECK(quantity > 0),
  unit_price numeric(12,2) NOT NULL CHECK(unit_price >= 0), line_total numeric(12,2) NOT NULL CHECK(line_total >= 0), UNIQUE(po_id,sku)
);
CREATE TABLE inventory.agent_decisions (
  decision_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, run_id uuid NOT NULL, decided_at date NOT NULL,
  decision text NOT NULL, rationale text NOT NULL, evidence jsonb NOT NULL DEFAULT '{}'
);

CREATE INDEX sales_history_date_idx ON inventory.sales_history(sku,sale_date DESC);
CREATE INDEX purchase_orders_run_status_idx ON inventory.purchase_orders(run_id,status);
CREATE INDEX purchase_orders_due_idx ON inventory.purchase_orders(status,due_on) WHERE status='sent';
CREATE INDEX po_lines_sku_idx ON inventory.po_lines(sku,po_id);
CREATE INDEX supplier_messages_scenario_idx ON inventory.supplier_messages(scenario);

-- Every demo table has RLS. No client-facing policies are defined.
DO $rls$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['suppliers','products','supplier_products','price_breaks','stock','sales_history','supplier_messages','demo_state','purchase_orders','po_lines','agent_decisions'] LOOP
    EXECUTE format('ALTER TABLE inventory.%I ENABLE ROW LEVEL SECURITY',t);
    EXECUTE format('REVOKE ALL ON inventory.%I FROM PUBLIC, anon, authenticated',t);
    EXECUTE format('GRANT SELECT,INSERT,UPDATE,DELETE ON inventory.%I TO service_role',t);
  END LOOP;
  FOREACH t IN ARRAY ARRAY['checkpoint_migrations','checkpoints','checkpoint_blobs','checkpoint_writes'] LOOP
    EXECUTE format('ALTER TABLE inventory_checkpoints.%I ENABLE ROW LEVEL SECURITY',t);
    EXECUTE format('REVOKE ALL ON inventory_checkpoints.%I FROM PUBLIC, anon, authenticated',t);
    EXECUTE format('GRANT SELECT,INSERT,UPDATE,DELETE ON inventory_checkpoints.%I TO service_role',t);
  END LOOP;
END $rls$;
REVOKE ALL ON SCHEMA inventory, inventory_checkpoints FROM PUBLIC, anon, authenticated;
GRANT USAGE ON SCHEMA inventory, inventory_checkpoints TO service_role;
GRANT USAGE,SELECT ON ALL SEQUENCES IN SCHEMA inventory TO service_role;
GRANT USAGE,SELECT ON ALL SEQUENCES IN SCHEMA inventory_checkpoints TO service_role;

COMMIT;
