-- Cover foreign-key lookups identified by the Supabase performance advisor.
BEGIN;
CREATE INDEX purchase_orders_supplier_id_idx ON inventory.purchase_orders(supplier_id);
CREATE INDEX supplier_messages_supplier_id_idx ON inventory.supplier_messages(supplier_id);
CREATE INDEX supplier_products_sku_idx ON inventory.supplier_products(sku);
COMMIT;
