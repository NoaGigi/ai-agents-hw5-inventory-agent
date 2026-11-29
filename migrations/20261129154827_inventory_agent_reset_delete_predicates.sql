-- Supabase safe-update protection requires every reset DELETE to have a predicate.
-- Preserve the already-applied fixture function while adding WHERE true to its 11
-- scoped inventory-schema deletes; the RPC still resets only this demo's fixtures.
DO $migration$
DECLARE
  v_definition text := pg_get_functiondef('inventory.reset_demo(text)'::regprocedure);
  v_original text;
  v_table text;
  v_count integer := 0;
BEGIN
  v_original := v_definition;
  FOREACH v_table IN ARRAY ARRAY[
    'agent_decisions','po_lines','purchase_orders','demo_state','supplier_messages',
    'sales_history','stock','price_breaks','supplier_products','products','suppliers'
  ] LOOP
    IF position(format('DELETE FROM %I;', v_table) IN v_definition) > 0 THEN
      v_definition := replace(
        v_definition,
        format('DELETE FROM %I;', v_table),
        format('DELETE FROM %I WHERE true;', v_table)
      );
      v_count := v_count + 1;
    END IF;
  END LOOP;
  IF v_count <> 11 OR v_definition = v_original THEN
    RAISE EXCEPTION 'Expected to add predicates to 11 reset deletes; changed %', v_count;
  END IF;
  IF v_definition ~ 'DELETE[[:space:]]+FROM[[:space:]]+(agent_decisions|po_lines|purchase_orders|demo_state|supplier_messages|sales_history|stock|price_breaks|supplier_products|products|suppliers)[[:space:]]*;' THEN
    RAISE EXCEPTION 'An unfiltered reset delete remains';
  END IF;
  EXECUTE v_definition;
END
$migration$;
