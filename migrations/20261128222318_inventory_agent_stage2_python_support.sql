-- Narrow RPC support needed by deterministic projections and trusted notebook controls.
-- No public.checkpoint_* table or inventory fixture is touched.
CREATE OR REPLACE FUNCTION public.inventory_agent_get_open_orders()
RETURNS jsonb
LANGUAGE sql STABLE SECURITY INVOKER
SET search_path=inventory,pg_temp
AS $$
  SELECT coalesce(jsonb_agg(jsonb_build_object(
    'po_id',o.po_id,'supplier_code',s.supplier_code,'status',o.status,'due_on',o.due_on,
    'lines',(SELECT coalesce(jsonb_agg(jsonb_build_object('sku',l.sku,'quantity',l.quantity) ORDER BY l.sku),'[]'::jsonb)
             FROM po_lines l WHERE l.po_id=o.po_id)
  ) ORDER BY o.due_on,o.po_id),'[]'::jsonb)
  FROM purchase_orders o JOIN suppliers s USING(supplier_id)
  JOIN demo_state d ON d.singleton AND d.run_id=o.run_id
  WHERE o.status='sent'
$$;

CREATE OR REPLACE FUNCTION public.inventory_agent_admin_reset(p_scenario text DEFAULT 'disruption')
RETURNS uuid LANGUAGE sql VOLATILE SECURITY INVOKER SET search_path=inventory,pg_temp
AS $$ SELECT inventory.reset_demo(p_scenario) $$;

CREATE OR REPLACE FUNCTION public.inventory_agent_admin_advance_clock(p_days integer)
RETURNS date LANGUAGE sql VOLATILE SECURITY INVOKER SET search_path=inventory,pg_temp
AS $$ SELECT inventory.advance_clock(p_days) $$;

REVOKE ALL ON FUNCTION public.inventory_agent_get_open_orders(),
  public.inventory_agent_admin_reset(text), public.inventory_agent_admin_advance_clock(integer)
  FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.inventory_agent_get_open_orders(),
  public.inventory_agent_admin_reset(text), public.inventory_agent_admin_advance_clock(integer)
  TO service_role;
