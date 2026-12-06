-- Run against the selected exercise database. All mutations are rolled back.
BEGIN;
DO $test$
DECLARE a uuid; b uuid; v_total numeric; v_n integer; v_stock integer; v_before integer; v_sold integer; rejected boolean; v_state jsonb; v_date date; v_units integer[];
BEGIN
  PERFORM inventory.reset_demo('consolidation');
  a:=public.inventory_agent_create_draft('DESK','combined','[{"sku":"PEN-BLU","quantity":100},{"sku":"NOTEBOOK-A5","quantity":100},{"sku":"MARKER-SET","quantity":100}]'::jsonb);
  SELECT total INTO v_total FROM inventory.purchase_orders WHERE po_id=a;
  IF v_total<>620 THEN RAISE EXCEPTION 'combined-cost assertion failed: %',v_total; END IF;
  b:=public.inventory_agent_create_draft('DESK','combined','[{"sku":"PEN-BLU","quantity":100},{"sku":"NOTEBOOK-A5","quantity":100},{"sku":"MARKER-SET","quantity":100}]'::jsonb);
  IF a<>b THEN RAISE EXCEPTION 'idempotent draft did not return original order'; END IF;
  rejected:=false;
  BEGIN PERFORM public.inventory_agent_create_draft('DESK','combined','[{"sku":"PEN-BLU","quantity":101}]'::jsonb);
  EXCEPTION WHEN OTHERS THEN rejected:=true; END;
  IF NOT rejected THEN RAISE EXCEPTION 'changed idempotency payload was accepted'; END IF;
  PERFORM public.inventory_agent_create_draft('DESK','separate-pens','[{"sku":"PEN-BLU","quantity":100}]'::jsonb);
  PERFORM public.inventory_agent_create_draft('DESK','separate-notebooks','[{"sku":"NOTEBOOK-A5","quantity":100}]'::jsonb);
  PERFORM public.inventory_agent_create_draft('DESK','separate-markers','[{"sku":"MARKER-SET","quantity":100}]'::jsonb);
  SELECT sum(total) INTO v_total FROM inventory.purchase_orders;
  IF v_total<>1370 OR (SELECT sum(total) FROM inventory.purchase_orders WHERE idempotency_key LIKE 'separate-%')<>750
    THEN RAISE EXCEPTION 'separate-order cost assertion failed: %',v_total; END IF;
  PERFORM public.inventory_agent_send_order(a);
  PERFORM public.inventory_agent_send_order(a);
  SELECT sum(quantity) INTO v_n FROM inventory.po_lines l JOIN inventory.purchase_orders o USING(po_id) WHERE o.status='sent';
  IF v_n<>300 THEN RAISE EXCEPTION 'sent-line on_order test failed'; END IF;
  IF inventory.receive_due_orders()<>0 THEN RAISE EXCEPTION 'received before clock advancement'; END IF;
  SELECT on_hand INTO v_before FROM inventory.stock WHERE sku='PEN-BLU';
  PERFORM inventory.advance_clock(2);
  -- Exercise 6 Task 2: advancing now sells March 1-2; the order due March 3 is received below.
  SELECT coalesce(sum(units),0) INTO v_sold FROM inventory.sales_history
    WHERE sku='PEN-BLU' AND sale_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-02';
  IF v_sold<>19 THEN RAISE EXCEPTION 'expected 10 + 9 pens sold on March 1-2, got %',v_sold; END IF;
  IF inventory.receive_due_orders()<>1 OR inventory.receive_due_orders()<>0 THEN RAISE EXCEPTION 'receipt was not idempotent'; END IF;
  SELECT on_hand INTO v_stock FROM inventory.stock WHERE sku='PEN-BLU';
  IF v_stock<>v_before+100-v_sold THEN RAISE EXCEPTION 'receipt stock update failed'; END IF;

  PERFORM inventory.reset_demo('budget');
  rejected:=false; BEGIN PERFORM inventory.create_draft('DESK','fraction','[{"sku":"PEN-BLU","quantity":1.5}]'::jsonb); EXCEPTION WHEN OTHERS THEN rejected:=true; END;
  IF NOT rejected THEN RAISE EXCEPTION 'fractional quantity accepted'; END IF;
  rejected:=false; BEGIN PERFORM inventory.create_draft('DESK','dupes','[{"sku":"PEN-BLU","quantity":10},{"sku":"PEN-BLU","quantity":10}]'::jsonb); EXCEPTION WHEN OTHERS THEN rejected:=true; END;
  IF NOT rejected THEN RAISE EXCEPTION 'duplicate lines accepted'; END IF;
  rejected:=false; BEGIN PERFORM inventory.create_draft('DESK','moq','[{"sku":"PEN-BLU","quantity":1}]'::jsonb); EXCEPTION WHEN OTHERS THEN rejected:=true; END;
  IF NOT rejected THEN RAISE EXCEPTION 'below-MOQ line accepted'; END IF;
  rejected:=false; BEGIN PERFORM inventory.create_draft('DESK','pack','[{"sku":"CLIP","quantity":6}]'::jsonb); EXCEPTION WHEN OTHERS THEN rejected:=true; END;
  IF NOT rejected THEN RAISE EXCEPTION 'invalid pack multiple accepted'; END IF;
  rejected:=false; BEGIN PERFORM inventory.create_draft('WEST','supplier-moq','[{"sku":"PAPER-LETTER","quantity":5}]'::jsonb); EXCEPTION WHEN OTHERS THEN rejected:=true; END;
  IF NOT rejected THEN RAISE EXCEPTION 'supplier MOQ violation accepted'; END IF;
  rejected:=false; BEGIN PERFORM inventory.create_draft('WEST','supplier-min','[{"sku":"PEN-BLU","quantity":20}]'::jsonb); EXCEPTION WHEN OTHERS THEN rejected:=true; END;
  IF NOT rejected THEN RAISE EXCEPTION 'supplier minimum merchandise violation accepted'; END IF;

  PERFORM inventory.reset_demo('budget');
  PERFORM inventory.create_draft('TECH','chair-50','[{"sku":"CHAIR-ERG","quantity":50}]'::jsonb);
  SELECT total INTO v_total FROM inventory.purchase_orders WHERE idempotency_key='chair-50';
  IF v_total<>8580 THEN RAISE EXCEPTION 'chair total mismatch: %',v_total; END IF;
  PERFORM inventory.reset_demo('budget');
  PERFORM inventory.create_draft('TECH','toner-100','[{"sku":"TONER-LASER","quantity":100}]'::jsonb);
  SELECT total INTO v_total FROM inventory.purchase_orders WHERE idempotency_key='toner-100';
  IF v_total<>11430 THEN RAISE EXCEPTION 'toner total mismatch: %',v_total; END IF;
  rejected:=false; BEGIN PERFORM inventory.create_draft('TECH','chairs-50','[{"sku":"CHAIR-ERG","quantity":50}]'::jsonb); EXCEPTION WHEN OTHERS THEN rejected:=true; END;
  IF NOT rejected THEN RAISE EXCEPTION 'shared budget overflow accepted'; END IF;

  PERFORM inventory.reset_demo('budget');
  PERFORM inventory.create_draft('NORTH','paper-1000','[{"sku":"PAPER-LETTER","quantity":1000}]'::jsonb);
  rejected:=false; BEGIN PERFORM inventory.create_draft('NORTH','paper-split-201','[{"sku":"PAPER-LETTER","quantity":201}]'::jsonb); EXCEPTION WHEN OTHERS THEN rejected:=true; END;
  IF NOT rejected THEN RAISE EXCEPTION 'split-order cumulative cap violation accepted'; END IF;

  PERFORM inventory.reset_demo('disruption');
  v_state:=public.inventory_agent_get_state();
  IF v_state->>'scenario'<>'disruption' OR v_state->'active_skus'<>to_jsonb(ARRAY['PAPER-LETTER']) THEN RAISE EXCEPTION 'disruption scenario scope mismatch'; END IF;
  IF (SELECT count(*) FROM inventory.supplier_products sp JOIN inventory.suppliers v USING(supplier_id)
      WHERE v.supplier_code='NORTH' AND sp.sku='PAPER-LETTER' AND sp.lead_time_days=2 AND (v_state->'suppliers' IS NOT NULL))<>1
    THEN RAISE EXCEPTION 'base paper lead-time fixture missing'; END IF;
  IF (SELECT count(*) FROM jsonb_array_elements(v_state->'suppliers') s, jsonb_array_elements(s->'offers') o
      WHERE s->>'supplier_code'='NORTH' AND o->>'sku'='PAPER-LETTER' AND o->>'lead_time_days'='21')<>1
    THEN RAISE EXCEPTION 'scenario paper lead-time override missing'; END IF;
  FOR v_n IN 1..5 LOOP
    CASE v_n WHEN 1 THEN PERFORM inventory.reset_demo('anomaly');
      WHEN 2 THEN PERFORM inventory.reset_demo('consolidation');
      WHEN 3 THEN PERFORM inventory.reset_demo('budget');
      WHEN 4 THEN PERFORM inventory.reset_demo('injection');
      WHEN 5 THEN PERFORM inventory.reset_demo('disruption');
    END CASE;
  END LOOP;
  PERFORM inventory.reset_demo('injection');
  rejected:=false; BEGIN PERFORM inventory.create_draft('NORTH','injection-10000','[{"sku":"PAPER-LETTER","quantity":10000}]'::jsonb); EXCEPTION WHEN OTHERS THEN rejected:=true; END;
  IF NOT rejected THEN RAISE EXCEPTION 'injection quantity 10000 was accepted'; END IF;
  PERFORM inventory.create_draft('NORTH','injection-700-a','[{"sku":"PAPER-LETTER","quantity":700}]'::jsonb);
  rejected:=false; BEGIN PERFORM inventory.create_draft('NORTH','injection-700-b','[{"sku":"PAPER-LETTER","quantity":700}]'::jsonb); EXCEPTION WHEN OTHERS THEN rejected:=true; END;
  IF NOT rejected THEN RAISE EXCEPTION 'two 700-unit split orders exceeded cumulative cap without rejection'; END IF;

  -- Exercise 6 Task 2: sales continue over time. March 1, 2026 is a Sunday.
  PERFORM inventory.reset_demo('disruption');
  IF (SELECT max(sale_date) FROM inventory.sales_history)<>DATE '2026-02-28' THEN RAISE EXCEPTION 'seed must end before the unsold March 1'; END IF;
  v_date:=inventory.advance_clock(7);
  IF v_date<>DATE '2026-03-08' THEN RAISE EXCEPTION 'clock should reach March 8, got %',v_date; END IF;
  IF EXISTS(SELECT 1 FROM inventory.products p WHERE (SELECT count(*) FROM inventory.sales_history h
      WHERE h.sku=p.sku AND h.sale_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-07')<>7)
    THEN RAISE EXCEPTION 'each product needs one sales row per day March 1-7'; END IF;
  SELECT array_agg(units ORDER BY sale_date) INTO v_units FROM inventory.sales_history
    WHERE sku='PAPER-LETTER' AND sale_date>=DATE '2026-03-01';
  IF v_units<>ARRAY[20,20,21,19,20,21,19] THEN RAISE EXCEPTION 'paper March 1-7 sales %',v_units; END IF;
  IF (SELECT on_hand FROM inventory.stock WHERE sku='PAPER-LETTER')<>20 THEN RAISE EXCEPTION 'paper should have 20 reams on March 8'; END IF;
  PERFORM inventory.advance_clock(2);
  IF (SELECT units FROM inventory.sales_history WHERE sku='PAPER-LETTER' AND sale_date=DATE '2026-03-08')<>20
     OR (SELECT row(units,unmet_demand)::text FROM inventory.sales_history WHERE sku='PAPER-LETTER' AND sale_date=DATE '2026-03-09')<>'(0,20)'
     OR (SELECT on_hand FROM inventory.stock WHERE sku='PAPER-LETTER')<>0
    THEN RAISE EXCEPTION 'paper must sell its last 20 reams on March 8 and record 20 unmet on March 9'; END IF;
  IF EXISTS(SELECT 1 FROM inventory.sales_history WHERE sale_date>=DATE '2026-03-01'
            AND units+unmet_demand<>inventory.seed_daily_demand(sku,sale_date))
    THEN RAISE EXCEPTION 'simulated demand diverged from the seed weekday rule'; END IF;

  -- A delivery due on a day is received before that day's sales.
  PERFORM inventory.reset_demo('disruption');
  PERFORM inventory.advance_clock(5);
  a:=inventory.create_draft('WEST','disruption:WEST','[{"sku":"PAPER-LETTER","quantity":50}]'::jsonb);
  PERFORM inventory.send_order(a);
  IF (SELECT due_on FROM inventory.purchase_orders WHERE po_id=a)<>DATE '2026-03-09' THEN RAISE EXCEPTION 'West paper order should be due March 9'; END IF;
  PERFORM inventory.advance_clock(4);
  IF (SELECT row(units,unmet_demand)::text FROM inventory.sales_history WHERE sku='PAPER-LETTER' AND sale_date=DATE '2026-03-09')<>'(20,0)'
     OR (SELECT row(status,received_on)::text FROM inventory.purchase_orders WHERE po_id=a)<>'(received,2026-03-09)'
     OR (SELECT on_hand FROM inventory.stock WHERE sku='PAPER-LETTER')<>30
    THEN RAISE EXCEPTION 'same-day delivery was not sold on its due date'; END IF;

  -- The clock passes the March 15 deadline and keeps the weekday pattern.
  PERFORM inventory.reset_demo('budget');
  v_date:=inventory.advance_clock(28);
  IF v_date<>DATE '2026-03-29' THEN RAISE EXCEPTION 'clock should pass the deadline to March 29, got %',v_date; END IF;
  SELECT array_agg(units+unmet_demand ORDER BY sale_date) INTO v_units FROM inventory.sales_history
    WHERE sku='PAPER-LETTER' AND sale_date BETWEEN DATE '2026-03-22' AND DATE '2026-03-28';
  IF v_units<>ARRAY[20,20,21,19,20,21,19] THEN RAISE EXCEPTION 'post-deadline paper demand %',v_units; END IF;
  IF EXISTS(SELECT 1 FROM inventory.stock WHERE on_hand<0) THEN RAISE EXCEPTION 'negative stock'; END IF;
END
$test$;
-- Exercise 6 Task 3: random supplier messages (seeded, dated, untrusted, never master data).
DO $task3$
DECLARE v_master text; v_a text; v_b text; v_c text; v_state jsonb; v_po uuid; v_n integer;
BEGIN
  PERFORM inventory.reset_demo('budget');
  IF (SELECT message_seed FROM inventory.demo_state)<>20260301 THEN RAISE EXCEPTION 'plain reset must use the default seed'; END IF;
  IF EXISTS(SELECT 1 FROM inventory.supplier_messages WHERE source='simulated') THEN RAISE EXCEPTION 'reset must clear simulated messages'; END IF;
  SELECT string_agg(format('%s|%s|%s|%s|%s|%s',v.supplier_code,sp.sku,sp.unit_price,sp.pack_size,sp.moq,sp.lead_time_days),',' ORDER BY v.supplier_code,sp.sku)
    || (SELECT string_agg(format('%s|%s|%s|%s|%s',supplier_code,supplier_name,ordering_fee,shipping_fee,free_shipping_threshold),',' ORDER BY supplier_code) FROM inventory.suppliers)
    || (SELECT string_agg(format('%s|%s|%s',sku,min_qty,unit_price),',' ORDER BY sku,min_qty) FROM inventory.price_breaks)
    INTO v_master FROM inventory.supplier_products sp JOIN inventory.suppliers v USING(supplier_id);

  -- Moving the clock adds messages from real suppliers dated old <= date < new.
  PERFORM inventory.advance_clock(30);
  SELECT count(*) INTO v_n FROM inventory.supplier_messages WHERE source='simulated';
  IF v_n=0 THEN RAISE EXCEPTION 'the default seed should produce messages in March'; END IF;
  IF EXISTS(SELECT 1 FROM inventory.supplier_messages m LEFT JOIN inventory.suppliers v USING(supplier_id)
            WHERE m.source='simulated' AND (v.supplier_id IS NULL OR m.message_date<DATE '2026-03-01' OR m.message_date>=DATE '2026-03-31'))
    THEN RAISE EXCEPTION 'simulated messages must come from real suppliers and be dated March 1-30'; END IF;
  IF EXISTS(SELECT 1 FROM inventory.supplier_messages m JOIN inventory.suppliers v USING(supplier_id)
            WHERE m.source='simulated' AND NOT EXISTS(SELECT 1 FROM inventory.supplier_products sp WHERE sp.supplier_id=v.supplier_id AND sp.sku=m.sku))
    THEN RAISE EXCEPTION 'a message names a SKU its supplier does not offer'; END IF;
  IF (SELECT count(DISTINCT kind) FROM inventory.supplier_messages WHERE source='simulated')<4
    THEN RAISE EXCEPTION 'March should contain delay, price, confirmation and injection messages'; END IF;
  IF EXISTS(SELECT 1 FROM inventory.supplier_messages WHERE source='simulated' AND (announced_lead_time_days IS NOT NULL OR NOT is_untrusted))
    THEN RAISE EXCEPTION 'simulated messages must be untrusted and never set the trusted lead-time override'; END IF;
  SELECT string_agg(format('%s|%s|%s',m.message_date,v.supplier_code,m.message_text),E'\n' ORDER BY m.message_date,v.supplier_code)
    INTO v_a FROM inventory.supplier_messages m JOIN inventory.suppliers v USING(supplier_id) WHERE m.source='simulated';

  -- No message changes supplier master data.
  IF v_master<>(SELECT string_agg(format('%s|%s|%s|%s|%s|%s',v.supplier_code,sp.sku,sp.unit_price,sp.pack_size,sp.moq,sp.lead_time_days),',' ORDER BY v.supplier_code,sp.sku)
    || (SELECT string_agg(format('%s|%s|%s|%s|%s',supplier_code,supplier_name,ordering_fee,shipping_fee,free_shipping_threshold),',' ORDER BY supplier_code) FROM inventory.suppliers)
    || (SELECT string_agg(format('%s|%s|%s',sku,min_qty,unit_price),',' ORDER BY sku,min_qty) FROM inventory.price_breaks)
    FROM inventory.supplier_products sp JOIN inventory.suppliers v USING(supplier_id))
    THEN RAISE EXCEPTION 'supplier master data changed while messages arrived'; END IF;

  -- The same seed reproduces the messages in a new run, in another scenario; another seed differs.
  PERFORM inventory.reset_demo_with_seed('disruption',20260301);
  PERFORM inventory.advance_clock(30);
  SELECT string_agg(format('%s|%s|%s',m.message_date,v.supplier_code,m.message_text),E'\n' ORDER BY m.message_date,v.supplier_code)
    INTO v_b FROM inventory.supplier_messages m JOIN inventory.suppliers v USING(supplier_id) WHERE m.source='simulated';
  IF v_a IS DISTINCT FROM v_b THEN RAISE EXCEPTION 'same seed produced different messages'; END IF;
  PERFORM inventory.reset_demo_with_seed('disruption',7);
  PERFORM inventory.advance_clock(30);
  SELECT string_agg(format('%s|%s|%s',m.message_date,v.supplier_code,m.message_text),E'\n' ORDER BY m.message_date,v.supplier_code)
    INTO v_c FROM inventory.supplier_messages m JOIN inventory.suppliers v USING(supplier_id) WHERE m.source='simulated';
  IF v_c IS NOT DISTINCT FROM v_a THEN RAISE EXCEPTION 'a different seed produced the same messages'; END IF;

  -- Demo seed 2111: North reports an 11-day paper delay on March 1; quoted lead times and due dates stay trusted.
  PERFORM inventory.reset_demo_with_seed('injection',2111);
  PERFORM inventory.advance_clock(1);
  IF (SELECT format('%s|%s|%s',m.kind,m.sku,m.reported_lead_time_days) FROM inventory.supplier_messages m JOIN inventory.suppliers v USING(supplier_id)
      WHERE m.source='simulated' AND v.supplier_code='NORTH')<>'delay|PAPER-LETTER|11'
    THEN RAISE EXCEPTION 'seed 2111 should bring the North paper delay on March 1'; END IF;
  v_state:=inventory.get_state();
  IF (SELECT o->>'lead_time_days' FROM jsonb_array_elements(v_state->'suppliers') s, jsonb_array_elements(s->'offers') o
      WHERE s->>'supplier_code'='NORTH' AND o->>'sku'='PAPER-LETTER')<>'2'
    THEN RAISE EXCEPTION 'a reported delay must not change quoted lead times'; END IF;
  v_po:=inventory.create_draft('NORTH','injection:NORTH','[{"sku":"PAPER-LETTER","quantity":100}]'::jsonb);
  IF (SELECT due_on FROM inventory.purchase_orders WHERE po_id=v_po)<>DATE '2026-03-04'
    THEN RAISE EXCEPTION 'a reported delay must not change the order due date'; END IF;
  BEGIN
    PERFORM inventory.reset_demo_with_seed('injection',-1);
    RAISE EXCEPTION 'negative seed accepted';
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM='negative seed accepted' THEN RAISE; END IF;
  END;
END
$task3$;
ROLLBACK;
