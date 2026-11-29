-- Return per-SKU quantities already reserved in the active run. Used only by
-- the deterministic planner to avoid suggesting orders beyond trusted caps.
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
    GROUP BY l.sku
  ) x
$$;
REVOKE ALL ON FUNCTION public.inventory_agent_get_order_usage() FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.inventory_agent_get_order_usage() TO service_role;
