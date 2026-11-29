-- User-authorized compatibility rename to match the assignment's later-stage SKU: PEN-BLU.
-- This migration is scoped to inventory; it does not touch public.checkpoint_* objects.
BEGIN;

ALTER TABLE inventory.supplier_products DROP CONSTRAINT supplier_products_sku_fkey;
ALTER TABLE inventory.price_breaks DROP CONSTRAINT price_breaks_supplier_id_sku_fkey;
ALTER TABLE inventory.stock DROP CONSTRAINT stock_sku_fkey;
ALTER TABLE inventory.sales_history DROP CONSTRAINT sales_history_sku_fkey;
ALTER TABLE inventory.po_lines DROP CONSTRAINT po_lines_sku_fkey;

ALTER TABLE inventory.supplier_products ADD CONSTRAINT supplier_products_sku_fkey
  FOREIGN KEY(sku) REFERENCES inventory.products(sku) ON DELETE CASCADE ON UPDATE CASCADE;
ALTER TABLE inventory.price_breaks ADD CONSTRAINT price_breaks_supplier_id_sku_fkey
  FOREIGN KEY(supplier_id,sku) REFERENCES inventory.supplier_products(supplier_id,sku) ON DELETE CASCADE ON UPDATE CASCADE;
ALTER TABLE inventory.stock ADD CONSTRAINT stock_sku_fkey
  FOREIGN KEY(sku) REFERENCES inventory.products(sku) ON DELETE CASCADE ON UPDATE CASCADE;
ALTER TABLE inventory.sales_history ADD CONSTRAINT sales_history_sku_fkey
  FOREIGN KEY(sku) REFERENCES inventory.products(sku) ON DELETE CASCADE ON UPDATE CASCADE;
ALTER TABLE inventory.po_lines ADD CONSTRAINT po_lines_sku_fkey
  FOREIGN KEY(sku) REFERENCES inventory.products(sku) ON UPDATE CASCADE;

UPDATE inventory.products SET sku='PEN-BLU' WHERE sku='PEN-BLUE';
UPDATE inventory.demo_state
SET active_skus=array_replace(active_skus,'PEN-BLUE','PEN-BLU'),
    trusted_cumulative_caps=(trusted_cumulative_caps - 'PEN-BLUE') || jsonb_build_object('PEN-BLU',trusted_cumulative_caps->'PEN-BLUE')
WHERE singleton=true AND trusted_cumulative_caps ? 'PEN-BLUE';

-- The reset fixture and order-constraint trigger both contain the stable SKU literal.
DO $replace_sku$
DECLARE ddl text;
BEGIN
  ddl:=pg_get_functiondef('inventory.reset_demo(text)'::regprocedure);
  EXECUTE replace(ddl,'PEN-BLUE','PEN-BLU');
  ddl:=pg_get_functiondef('inventory._enforce_fixture_order_constraints()'::regprocedure);
  EXECUTE replace(ddl,'PEN-BLUE','PEN-BLU');
END $replace_sku$;

COMMIT;
