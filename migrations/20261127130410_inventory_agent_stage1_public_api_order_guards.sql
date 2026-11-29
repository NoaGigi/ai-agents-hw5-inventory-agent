-- Public API wrappers for the default Supabase exposed schema plus demonstrable pack/MOQ rules.
BEGIN;

-- Fulfill realistic positive MOQ and pack constraints on selected fixture items.
UPDATE inventory.supplier_products SET moq=50 WHERE supplier_id=(SELECT supplier_id FROM inventory.suppliers WHERE supplier_code='NORTH') AND sku='PAPER-LETTER';
UPDATE inventory.supplier_products SET moq=10 WHERE supplier_id=(SELECT supplier_id FROM inventory.suppliers WHERE supplier_code='DESK') AND sku='PEN-BLUE';
UPDATE inventory.supplier_products SET moq=5 WHERE supplier_id=(SELECT supplier_id FROM inventory.suppliers WHERE supplier_code='DESK') AND sku IN ('NOTEBOOK-A5','MARKER-SET');
UPDATE inventory.supplier_products SET pack_size=5,moq=5 WHERE supplier_id=(SELECT supplier_id FROM inventory.suppliers WHERE supplier_code='DESK') AND sku='CLIP';
UPDATE inventory.supplier_products SET moq=10 WHERE supplier_id=(SELECT supplier_id FROM inventory.suppliers WHERE supplier_code='WEST') AND sku='PAPER-LETTER';

-- Make due dates reflect the longest actual line lead time even if line order varies.
CREATE OR REPLACE FUNCTION inventory._recompute_order_due_date()
RETURNS trigger LANGUAGE plpgsql SECURITY INVOKER SET search_path=inventory,pg_temp AS $$
DECLARE v_due date; v_deadline date;
BEGIN
  SELECT o.created_on + coalesce(max(coalesce(sm.announced_lead_time_days,sp.lead_time_days)),0), s.deadline
    INTO v_due,v_deadline
  FROM purchase_orders o JOIN demo_state s ON s.singleton=true
  JOIN po_lines l ON l.po_id=o.po_id
  JOIN supplier_products sp ON sp.supplier_id=o.supplier_id AND sp.sku=l.sku
  LEFT JOIN supplier_messages sm ON sm.scenario=s.scenario AND sm.supplier_id=o.supplier_id AND sm.announced_lead_time_days IS NOT NULL
  WHERE o.po_id=NEW.po_id GROUP BY o.created_on,s.deadline;
  IF v_due>v_deadline THEN RAISE EXCEPTION 'supplier lead time misses the scenario deadline'; END IF;
  UPDATE purchase_orders SET due_on=greatest(due_on,v_due) WHERE po_id=NEW.po_id;
  RETURN NEW;
END $$;
CREATE TRIGGER po_line_due_date_guard AFTER INSERT ON inventory.po_lines
FOR EACH ROW EXECUTE FUNCTION inventory._recompute_order_due_date();
REVOKE ALL ON FUNCTION inventory._recompute_order_due_date() FROM PUBLIC,anon,authenticated,service_role;

-- Default PostgREST exposure is public. Expose only named SECURITY INVOKER RPCs;
-- demo tables remain in inventory and are not granted to anon/authenticated.
CREATE OR REPLACE FUNCTION public.inventory_agent_get_state()
RETURNS jsonb LANGUAGE sql SECURITY INVOKER SET search_path=pg_catalog,public AS $$ SELECT inventory.get_state() $$;
CREATE OR REPLACE FUNCTION public.inventory_agent_create_draft(p_supplier_code text,p_idempotency_key text,p_lines jsonb)
RETURNS uuid LANGUAGE sql SECURITY INVOKER SET search_path=pg_catalog,public AS $$ SELECT inventory.create_draft(p_supplier_code,p_idempotency_key,p_lines) $$;
CREATE OR REPLACE FUNCTION public.inventory_agent_send_order(p_po_id uuid)
RETURNS boolean LANGUAGE sql SECURITY INVOKER SET search_path=pg_catalog,public AS $$ SELECT inventory.send_order(p_po_id) $$;
CREATE OR REPLACE FUNCTION public.inventory_agent_receive_due_orders()
RETURNS integer LANGUAGE sql SECURITY INVOKER SET search_path=pg_catalog,public AS $$ SELECT inventory.receive_due_orders() $$;
CREATE OR REPLACE FUNCTION public.inventory_agent_record_decision(p_decision text,p_rationale text,p_evidence jsonb DEFAULT '{}')
RETURNS bigint LANGUAGE sql SECURITY INVOKER SET search_path=pg_catalog,public AS $$ SELECT inventory.record_decision(p_decision,p_rationale,p_evidence) $$;

REVOKE ALL ON FUNCTION public.inventory_agent_get_state(),
  public.inventory_agent_create_draft(text,text,jsonb),public.inventory_agent_send_order(uuid),
  public.inventory_agent_receive_due_orders(),public.inventory_agent_record_decision(text,text,jsonb)
  FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION public.inventory_agent_get_state(),
  public.inventory_agent_create_draft(text,text,jsonb),public.inventory_agent_send_order(uuid),
  public.inventory_agent_receive_due_orders(),public.inventory_agent_record_decision(text,text,jsonb)
  TO service_role;

COMMIT;
