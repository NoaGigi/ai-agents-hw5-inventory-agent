-- Exercise 6, Task 5: cancel a draft or sent order that has not been delivered.
--
-- A cancelled order keeps its row (audit trail) with status 'cancelled', the simulated date it was
-- cancelled and a reason. It no longer reserves budget or trusted SKU caps, is never received, and
-- is not incoming stock. Its idempotency key stays taken: a replacement order needs its own key
-- (in the agent, a different supplier), so a cancelled order is never silently revived.
BEGIN;

-- 1. Status and audit columns.
ALTER TABLE inventory.purchase_orders DROP CONSTRAINT purchase_orders_status_check;
ALTER TABLE inventory.purchase_orders
  ADD CONSTRAINT purchase_orders_status_check CHECK (status IN ('draft','sent','received','cancelled')),
  ADD COLUMN cancelled_on date,
  ADD COLUMN cancel_reason text,
  ADD CONSTRAINT purchase_orders_cancel_shape CHECK (
    (status = 'cancelled') = (cancelled_on IS NOT NULL)
    AND (status = 'cancelled') = (cancel_reason IS NOT NULL)
    AND (cancel_reason IS NULL OR length(cancel_reason) BETWEEN 1 AND 500));

-- 2. The cancel operation.
CREATE OR REPLACE FUNCTION inventory.cancel_order(p_po_id uuid, p_reason text)
RETURNS jsonb LANGUAGE plpgsql SECURITY INVOKER SET search_path=inventory,pg_temp AS $$
DECLARE s demo_state%ROWTYPE; o purchase_orders%ROWTYPE; v_reason text := btrim(coalesce(p_reason,''));
BEGIN
  -- Serialize with draft/send/receive/clock/reset through the shared state row.
  SELECT * INTO s FROM demo_state WHERE singleton=true FOR UPDATE;
  IF length(v_reason) < 1 OR length(v_reason) > 500 THEN
    RAISE EXCEPTION 'a cancellation reason of 1 to 500 characters is required';
  END IF;
  SELECT * INTO o FROM purchase_orders WHERE po_id=p_po_id FOR UPDATE;
  IF NOT FOUND OR o.run_id<>s.run_id THEN RAISE EXCEPTION 'order not found for current run'; END IF;
  IF o.status='cancelled' THEN RAISE EXCEPTION 'order is already cancelled'; END IF;
  IF o.status='received' THEN RAISE EXCEPTION 'order was already received and cannot be cancelled'; END IF;
  IF o.status='sent' AND o.due_on<=s.simulated_date THEN
    RAISE EXCEPTION 'order is due on or before the simulated date and is being received; it cannot be cancelled';
  END IF;
  UPDATE purchase_orders SET status='cancelled', cancelled_on=s.simulated_date, cancel_reason=v_reason
    WHERE po_id=p_po_id;
  RETURN jsonb_build_object('po_id',o.po_id,'previous_status',o.status,'status','cancelled',
    'cancelled_on',s.simulated_date,'released_total',o.total,'due_on',o.due_on,
    'supplier_code',(SELECT supplier_code FROM suppliers WHERE supplier_id=o.supplier_id));
END $$;

CREATE OR REPLACE FUNCTION public.inventory_agent_cancel_order(p_po_id uuid, p_reason text)
RETURNS jsonb LANGUAGE sql SECURITY INVOKER SET search_path=pg_catalog,public
AS $$ SELECT inventory.cancel_order(p_po_id, p_reason) $$;

-- 3. Cancelled orders reserve no budget or caps, and their key cannot be replayed.
--    Patched in place from the live definitions; each fragment must be found exactly once.
DO $cancel_patches$
DECLARE
  v_def text;
  v_fragment text;
  v_patches text[][];
  i integer;
BEGIN
  v_def := pg_get_functiondef('inventory.create_draft(text,text,jsonb)'::regprocedure);
  v_patches := ARRAY[
    ARRAY['IF FOUND THEN',
          'IF FOUND THEN IF (SELECT status FROM purchase_orders WHERE po_id=v_po)=''cancelled'' THEN '
          || 'RAISE EXCEPTION ''order % with this idempotency key was cancelled; its key cannot be reused'',v_po; END IF;'],
    ARRAY['WHERE l.sku=v_sku AND o.run_id=s.run_id)+v_qty',
          'WHERE l.sku=v_sku AND o.run_id=s.run_id AND o.status<>''cancelled'')+v_qty'],
    ARRAY['(SELECT coalesce(sum(total),0) FROM purchase_orders WHERE run_id=s.run_id)+v_total',
          '(SELECT coalesce(sum(total),0) FROM purchase_orders WHERE run_id=s.run_id AND status<>''cancelled'')+v_total']
  ];
  FOR i IN 1..array_length(v_patches,1) LOOP
    v_fragment := v_patches[i][1];
    IF (length(v_def) - length(replace(v_def, v_fragment, ''))) / length(v_fragment) <> 1 THEN
      RAISE EXCEPTION 'create_draft fragment % not found exactly once; refusing to guess', i;
    END IF;
    v_def := replace(v_def, v_fragment, v_patches[i][2]);
  END LOOP;
  EXECUTE v_def;

  v_def := pg_get_functiondef('inventory.get_state()'::regprocedure);
  v_fragment := '(SELECT sum(total) FROM purchase_orders WHERE run_id=s.run_id)';
  IF (length(v_def) - length(replace(v_def, v_fragment, ''))) / length(v_fragment) <> 1 THEN
    RAISE EXCEPTION 'get_state budget fragment not found exactly once; refusing to guess';
  END IF;
  EXECUTE replace(v_def, v_fragment, '(SELECT sum(total) FROM purchase_orders WHERE run_id=s.run_id AND status<>''cancelled'')');
END
$cancel_patches$;

-- Per-SKU reserved quantities for the planner: cancelled orders reserve nothing.
CREATE OR REPLACE FUNCTION public.inventory_agent_get_order_usage()
RETURNS jsonb
LANGUAGE sql STABLE SECURITY INVOKER
SET search_path=inventory,pg_temp
AS $$
  SELECT coalesce(jsonb_object_agg(x.sku,x.quantity),'{}'::jsonb)
  FROM (
    SELECT l.sku,sum(l.quantity)::integer AS quantity
    FROM po_lines l
    JOIN purchase_orders o USING(po_id)
    JOIN demo_state d ON d.singleton AND d.run_id=o.run_id
    WHERE o.status<>'cancelled'
    GROUP BY l.sku
  ) x
$$;

-- Sent (incoming) orders, now with the dates a reported delay is measured from.
CREATE OR REPLACE FUNCTION public.inventory_agent_get_open_orders()
RETURNS jsonb
LANGUAGE sql STABLE SECURITY INVOKER
SET search_path=inventory,pg_temp
AS $$
  SELECT coalesce(jsonb_agg(jsonb_build_object(
    'po_id',o.po_id,'supplier_code',s.supplier_code,'status',o.status,'due_on',o.due_on,
    'created_on',o.created_on,'sent_on',o.sent_on,
    'lines',(SELECT coalesce(jsonb_agg(jsonb_build_object('sku',l.sku,'quantity',l.quantity) ORDER BY l.sku),'[]'::jsonb)
             FROM po_lines l WHERE l.po_id=o.po_id)
  ) ORDER BY o.due_on,o.po_id),'[]'::jsonb)
  FROM purchase_orders o JOIN suppliers s USING(supplier_id)
  JOIN demo_state d ON d.singleton AND d.run_id=o.run_id
  WHERE o.status='sent'
$$;

-- Current-run orders, now with the sent and cancellation dates and the cancellation reason.
CREATE OR REPLACE FUNCTION public.inventory_agent_get_run_orders()
RETURNS jsonb
LANGUAGE sql STABLE SECURITY INVOKER
SET search_path=inventory,pg_temp
AS $$
  SELECT coalesce(jsonb_agg(jsonb_build_object(
    'po_id',o.po_id,'supplier_code',s.supplier_code,'status',o.status,
    'idempotency_key',o.idempotency_key,'due_on',o.due_on,
    'created_on',o.created_on,'sent_on',o.sent_on,
    'cancelled_on',o.cancelled_on,'cancel_reason',o.cancel_reason,
    'merchandise',o.merchandise,'ordering_fee',o.ordering_fee,
    'shipping',o.shipping,'total',o.total,
    'lines',(SELECT coalesce(jsonb_agg(jsonb_build_object(
       'sku',l.sku,'quantity',l.quantity,'unit_price',l.unit_price,'line_total',l.line_total
    ) ORDER BY l.sku),'[]'::jsonb) FROM po_lines l WHERE l.po_id=o.po_id)
  ) ORDER BY o.created_on,o.po_id),'[]'::jsonb)
  FROM purchase_orders o
  JOIN suppliers s USING(supplier_id)
  JOIN demo_state d ON d.singleton AND d.run_id=o.run_id
$$;

-- 4. Privileges: service_role only (CREATE OR REPLACE keeps existing grants; restate them).
REVOKE ALL ON FUNCTION inventory.cancel_order(uuid,text), public.inventory_agent_cancel_order(uuid,text),
  inventory.create_draft(text,text,jsonb), inventory.get_state(),
  public.inventory_agent_get_order_usage(), public.inventory_agent_get_open_orders(),
  public.inventory_agent_get_run_orders()
  FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION inventory.cancel_order(uuid,text), public.inventory_agent_cancel_order(uuid,text),
  inventory.create_draft(text,text,jsonb), inventory.get_state(),
  public.inventory_agent_get_order_usage(), public.inventory_agent_get_open_orders(),
  public.inventory_agent_get_run_orders()
  TO service_role;

-- 5. Self-checks (read-only).
DO $verify$
BEGIN
  IF position('cancelled' IN pg_get_functiondef('inventory.create_draft(text,text,jsonb)'::regprocedure)) = 0
     OR position('cancelled' IN pg_get_functiondef('inventory.get_state()'::regprocedure)) = 0 THEN
    RAISE EXCEPTION 'cancel patches missing';
  END IF;
  IF has_function_privilege('anon','public.inventory_agent_cancel_order(uuid,text)','EXECUTE')
     OR has_function_privilege('authenticated','public.inventory_agent_cancel_order(uuid,text)','EXECUTE')
     OR NOT has_function_privilege('service_role','public.inventory_agent_cancel_order(uuid,text)','EXECUTE') THEN
    RAISE EXCEPTION 'cancel RPC privileges are wrong';
  END IF;
END
$verify$;

COMMIT;
