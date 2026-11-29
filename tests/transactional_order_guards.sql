-- Run against the selected exercise database. All mutations are rolled back.
BEGIN;
DO $test$
DECLARE a uuid; b uuid; v_total numeric; v_n integer; v_stock integer; v_before integer; rejected boolean; v_state jsonb;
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
  IF inventory.receive_due_orders()<>1 OR inventory.receive_due_orders()<>0 THEN RAISE EXCEPTION 'receipt was not idempotent'; END IF;
  SELECT on_hand INTO v_stock FROM inventory.stock WHERE sku='PEN-BLU';
  IF v_stock<>v_before+100 THEN RAISE EXCEPTION 'receipt stock update failed'; END IF;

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
END
$test$;
ROLLBACK;
