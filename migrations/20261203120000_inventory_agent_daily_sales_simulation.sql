-- Exercise 6, Task 2: sales continue over time.
--
-- Day convention: demo_state.simulated_date is "today, not yet sold". Advancing the
-- clock from day A to day B simulates each day d = A .. B-1 in order:
--   1. sent orders due on or before d are received first (same-day deliveries can sell);
--   2. every active product sells the seed's weekday demand for d, capped at on-hand
--      stock; stock never goes below zero and the shortfall is stored as unmet_demand.
-- The clock is no longer stopped at the March 15 deadline. Draft creation still
-- rejects orders whose delivery would miss the deadline (unchanged in this migration).
--
-- The seed history now ends on February 28 (the day before the first simulated date),
-- so "today" is never pre-sold. The live demo is re-seeded at the end of this migration.
BEGIN;

ALTER TABLE inventory.sales_history
  ADD COLUMN unmet_demand integer NOT NULL DEFAULT 0 CHECK (unmet_demand >= 0);
COMMENT ON COLUMN inventory.sales_history.units IS
  'Units actually sold that day (capped at stock on hand).';
COMMENT ON COLUMN inventory.sales_history.unmet_demand IS
  'Seed weekday demand that could not be sold because stock ran out.';

-- 1. The seed's weekday rule (migration 20261127130121) as one reusable function.
--    The February 14 PEN-BLU spike is a one-off annotated event, not part of the rule.
CREATE OR REPLACE FUNCTION inventory.seed_daily_demand(p_sku text, p_day date)
RETURNS integer LANGUAGE sql IMMUTABLE SECURITY INVOKER SET search_path=inventory,pg_temp AS $$
  SELECT CASE p_sku WHEN 'PAPER-LETTER' THEN 20 + ((extract(isodow FROM p_day)::int % 3)-1)
    WHEN 'PEN-BLU' THEN 10 + ((extract(isodow FROM p_day)::int % 5)-2)
    WHEN 'NOTEBOOK-A5' THEN 6 + ((extract(isodow FROM p_day)::int % 3)-1)
    WHEN 'MARKER-SET' THEN 4 + ((extract(isodow FROM p_day)::int % 3)-1)
    ELSE 2 + (extract(isodow FROM p_day)::int % 3) END
$$;

-- 2. Seed history: 180 days ending February 28 instead of March 1.
DO $shift_seed$
DECLARE
  v_definition text := pg_get_functiondef('inventory.reset_demo(text)'::regprocedure);
  v_old text := 'generate_series(DATE ''2026-03-01'' - 179, DATE ''2026-03-01'', interval ''1 day'')';
  v_new text := 'generate_series(DATE ''2026-03-01'' - 180, DATE ''2026-03-01'' - 1, interval ''1 day'')';
BEGIN
  IF position(v_old IN v_definition) = 0 THEN
    RAISE EXCEPTION 'reset_demo seed series not found; refusing to guess the fixture text';
  END IF;
  v_definition := replace(v_definition, v_old, v_new);
  v_definition := replace(v_definition, '180 daily records ending March 1, 2026.',
                                        '180 daily records ending February 28, 2026 (March 1 is not yet sold).');
  EXECUTE v_definition;
END
$shift_seed$;

-- 3. Receipt of sent orders due on or before a given day (shared by both callers).
CREATE OR REPLACE FUNCTION inventory._receive_orders_due_by(p_day date)
RETURNS integer LANGUAGE plpgsql SECURITY INVOKER SET search_path=inventory,pg_temp AS $$
DECLARE s demo_state%ROWTYPE; o record; l record; n integer:=0;
BEGIN
  SELECT * INTO s FROM demo_state WHERE singleton=true FOR UPDATE;
  FOR o IN SELECT po_id FROM purchase_orders
           WHERE run_id=s.run_id AND status='sent' AND due_on<=p_day
           ORDER BY due_on,po_id FOR UPDATE LOOP
    FOR l IN SELECT sku,quantity FROM po_lines WHERE po_id=o.po_id LOOP
      UPDATE stock SET on_hand=on_hand+l.quantity WHERE sku=l.sku;
    END LOOP;
    UPDATE purchase_orders SET status='received',received_on=p_day WHERE po_id=o.po_id AND status='sent';
    IF FOUND THEN n:=n+1; END IF;
  END LOOP;
  RETURN n;
END $$;

-- Deliveries due "today" arrive at the start of the day, before today's sales.
CREATE OR REPLACE FUNCTION inventory.receive_due_orders()
RETURNS integer LANGUAGE plpgsql SECURITY INVOKER SET search_path=inventory,pg_temp AS $$
DECLARE s demo_state%ROWTYPE;
BEGIN
  SELECT * INTO s FROM demo_state WHERE singleton=true FOR UPDATE;
  RETURN _receive_orders_due_by(s.simulated_date);
END $$;

-- 4. Advance the clock day by day: receive, then sell. No deadline limit.
CREATE OR REPLACE FUNCTION inventory.advance_clock(p_days integer)
RETURNS date LANGUAGE plpgsql SECURITY INVOKER SET search_path=inventory,pg_temp AS $$
DECLARE s demo_state%ROWTYPE; d date; v_target date; r record; v_demand integer; v_sold integer;
BEGIN
  IF p_days IS NULL OR p_days<1 OR p_days>90 THEN RAISE EXCEPTION 'clock advance must be 1..90 days'; END IF;
  SELECT * INTO s FROM demo_state WHERE singleton=true FOR UPDATE;
  v_target:=s.simulated_date+p_days;
  d:=s.simulated_date;
  WHILE d<v_target LOOP
    PERFORM _receive_orders_due_by(d);
    FOR r IN SELECT st.sku,st.on_hand FROM stock st JOIN products p USING(sku)
             WHERE p.active ORDER BY st.sku FOR UPDATE OF st LOOP
      v_demand:=seed_daily_demand(r.sku,d);
      v_sold:=least(r.on_hand,v_demand);
      UPDATE stock SET on_hand=on_hand-v_sold WHERE sku=r.sku;
      -- A plain INSERT: a pre-existing row for d would mean the day was already sold.
      INSERT INTO sales_history(sku,sale_date,units,unmet_demand,annotation)
        VALUES(r.sku,d,v_sold,v_demand-v_sold,NULL);
    END LOOP;
    d:=d+1;
  END LOOP;
  UPDATE demo_state SET simulated_date=v_target,updated_at=now() WHERE singleton=true;
  RETURN v_target;
END $$;

-- 5. Expose unmet demand in the daily sales returned by get_state.
DO $state_unmet$
DECLARE
  v_definition text := pg_get_functiondef('inventory.get_state()'::regprocedure);
  v_old text := 'jsonb_build_object(''date'',h.sale_date,''units'',h.units,''annotation'',h.annotation)';
  v_new text := 'jsonb_build_object(''date'',h.sale_date,''units'',h.units,''unmet_demand'',h.unmet_demand,''annotation'',h.annotation)';
BEGIN
  IF position(v_old IN v_definition) = 0 THEN
    RAISE EXCEPTION 'get_state daily_sales object not found';
  END IF;
  EXECUTE replace(v_definition, v_old, v_new);
END
$state_unmet$;

REVOKE ALL ON FUNCTION inventory.seed_daily_demand(text,date), inventory._receive_orders_due_by(date)
  FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION inventory.seed_daily_demand(text,date), inventory._receive_orders_due_by(date)
  TO service_role;

-- 6. Re-seed the live demo in its current scenario so March 1 is unsold, then prove
--    that every non-annotated seed row follows the same rule the clock now uses.
SELECT inventory.reset_demo(coalesce((SELECT scenario FROM inventory.demo_state WHERE singleton), 'disruption'));
DO $verify$
BEGIN
  IF (SELECT count(*) FROM inventory.sales_history) <> 2160
     OR (SELECT max(sale_date) FROM inventory.sales_history) <> DATE '2026-02-28'
     OR (SELECT min(sale_date) FROM inventory.sales_history) <> DATE '2025-09-02' THEN
    RAISE EXCEPTION 'seed history must be 2,160 rows from 2025-09-02 to 2026-02-28';
  END IF;
  IF EXISTS (SELECT 1 FROM inventory.sales_history
             WHERE annotation IS NULL AND units <> inventory.seed_daily_demand(sku, sale_date)) THEN
    RAISE EXCEPTION 'seed_daily_demand does not reproduce the seeded sales history';
  END IF;
END
$verify$;

COMMIT;
