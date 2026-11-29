-- A modest West Supply minimum merchandise order value exercises supplier minimum rejection.
BEGIN;
UPDATE inventory.suppliers SET min_order_value=50 WHERE supplier_code='WEST';
CREATE OR REPLACE FUNCTION inventory._enforce_fixture_supplier_minimum()
RETURNS trigger LANGUAGE plpgsql SECURITY INVOKER SET search_path=inventory,pg_temp AS $$
BEGIN
  IF NEW.supplier_code='WEST' THEN NEW.min_order_value:=50; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER enforce_fixture_supplier_minimum
BEFORE INSERT OR UPDATE OF min_order_value ON inventory.suppliers
FOR EACH ROW EXECUTE FUNCTION inventory._enforce_fixture_supplier_minimum();
REVOKE ALL ON FUNCTION inventory._enforce_fixture_supplier_minimum() FROM PUBLIC,anon,authenticated,service_role;
COMMIT;
