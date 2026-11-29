-- Narrow read of current-run order identity, status, due date, and lines so the
-- agent can reuse idempotency keys instead of creating duplicate/split orders.
CREATE OR REPLACE FUNCTION public.inventory_agent_get_run_orders()
RETURNS jsonb
LANGUAGE sql STABLE SECURITY INVOKER
SET search_path=inventory,pg_temp
AS $$
  SELECT coalesce(jsonb_agg(jsonb_build_object(
    'po_id',o.po_id,'supplier_code',s.supplier_code,'status',o.status,
    'idempotency_key',o.idempotency_key,'due_on',o.due_on,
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
REVOKE ALL ON FUNCTION public.inventory_agent_get_run_orders() FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.inventory_agent_get_run_orders() TO service_role;
