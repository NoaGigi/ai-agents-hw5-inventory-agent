-- Ensure deterministic fixture MOQs/packs survive every explicit demo reset.
BEGIN;
CREATE OR REPLACE FUNCTION inventory._enforce_fixture_order_constraints()
RETURNS trigger LANGUAGE plpgsql SECURITY INVOKER SET search_path=inventory,pg_temp AS $$
DECLARE c text;
BEGIN
  SELECT supplier_code INTO c FROM suppliers WHERE supplier_id=NEW.supplier_id;
  IF c='NORTH' AND NEW.sku='PAPER-LETTER' THEN NEW.moq:=50; END IF;
  IF c='WEST' AND NEW.sku='PAPER-LETTER' THEN NEW.moq:=10; END IF;
  IF c='DESK' AND NEW.sku='PEN-BLUE' THEN NEW.moq:=10; END IF;
  IF c='DESK' AND NEW.sku IN ('NOTEBOOK-A5','MARKER-SET') THEN NEW.moq:=5; END IF;
  IF c='DESK' AND NEW.sku='CLIP' THEN NEW.pack_size:=5; NEW.moq:=5; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER enforce_fixture_order_constraints
BEFORE INSERT OR UPDATE OF pack_size,moq ON inventory.supplier_products
FOR EACH ROW EXECUTE FUNCTION inventory._enforce_fixture_order_constraints();
REVOKE ALL ON FUNCTION inventory._enforce_fixture_order_constraints() FROM PUBLIC,anon,authenticated,service_role;
COMMIT;
