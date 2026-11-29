"""Optional PostgreSQL integration tests. TEST_DATABASE_URL must be explicit and disposable."""
import json
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from urllib.parse import urlparse

import pytest

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not URL,
    reason="Set TEST_DATABASE_URL to an explicitly configured disposable PostgreSQL database",
)


def connect():
    import psycopg

    host = (urlparse(URL).hostname or "").lower()
    if "fosltkglzeutsegrcgfx" in host:
        pytest.fail("Refusing the live club-chatbot Supabase project")
    return psycopg.connect(URL)


def test_rpc_guards_idempotency_receipt_and_rollback():
    conn = connect()
    try:
        cur = conn.cursor()
        cur.execute("SELECT to_regclass('inventory.demo_state')")
        assert cur.fetchone()[0] is not None, "Apply migrations to the disposable database first"
        cur.execute("SELECT count(*) FROM inventory.purchase_orders")
        assert cur.fetchone()[0] == 0, "TEST_DATABASE_URL must point to an empty disposable DB"
        cur.execute("SELECT public.inventory_agent_admin_reset('budget')")
        cur.execute("SAVEPOINT invalid_order")
        with pytest.raises(Exception):
            cur.execute("SELECT public.inventory_agent_create_draft('TECH','bad','[{\"sku\":\"TONER-LASER\",\"quantity\":1.5}]'::jsonb)")
        cur.execute("ROLLBACK TO SAVEPOINT invalid_order")
        cur.execute("SELECT public.inventory_agent_create_draft('TECH','once','[{\"sku\":\"TONER-LASER\",\"quantity\":100}]'::jsonb)")
        po = cur.fetchone()[0]
        cur.execute("SELECT public.inventory_agent_send_order(%s)", (po,))
        assert cur.fetchone()[0] is True
        cur.execute("SELECT public.inventory_agent_send_order(%s)", (po,))
        assert cur.fetchone()[0] is True
        cur.execute("SELECT public.inventory_agent_admin_advance_clock(4)")
        cur.execute("SELECT public.inventory_agent_receive_due_orders()")
        assert cur.fetchone()[0] == 1
        cur.execute("SELECT public.inventory_agent_receive_due_orders()")
        assert cur.fetchone()[0] == 0
        cur.execute("SELECT public.inventory_agent_create_draft('TECH','once','[{\"sku\":\"TONER-LASER\",\"quantity\":100}]'::jsonb)")
        assert cur.fetchone()[0] == po
        cur.execute("SAVEPOINT changed_payload")
        with pytest.raises(Exception):
            cur.execute("SELECT public.inventory_agent_create_draft('TECH','once','[{\"sku\":\"CHAIR-ERG\",\"quantity\":50}]'::jsonb)")
        cur.execute("ROLLBACK TO SAVEPOINT changed_payload")
        cur.execute("SELECT public.inventory_agent_create_draft('NORTH','paper-first','[{\"sku\":\"PAPER-LETTER\",\"quantity\":1000}]'::jsonb)")
        cur.execute("SAVEPOINT split_cap")
        with pytest.raises(Exception):
            cur.execute("SELECT public.inventory_agent_create_draft('WEST','paper-split','[{\"sku\":\"PAPER-LETTER\",\"quantity\":201}]'::jsonb)")
        cur.execute("ROLLBACK TO SAVEPOINT split_cap")
    finally:
        conn.rollback()
        conn.close()


def test_concurrent_budget_enforcement():
    # Two committed drafts compete for $20,000: $11,430 toner and $8,580 chairs.
    with connect() as conn:
        assert conn.execute("SELECT count(*) FROM inventory.purchase_orders").fetchone()[0] == 0, \
            "TEST_DATABASE_URL must point to an empty disposable DB"
        conn.execute("SELECT public.inventory_agent_admin_reset('budget')")
    barrier = Barrier(2)

    def attempt(key, sku, qty):
        with connect() as conn:
            try:
                barrier.wait(timeout=10)
                with conn.transaction():
                    payload = json.dumps([{"sku": sku, "quantity": qty}])
                    conn.execute("SELECT public.inventory_agent_create_draft('TECH',%s,%s::jsonb)", (key, payload))
                return True
            except Exception:
                return False

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, [("race-toner", "TONER-LASER", 100), ("race-chair", "CHAIR-ERG", 50)]))
        assert sum(results) == 1
        with connect() as conn:
            total = conn.execute("SELECT sum(total) FROM inventory.purchase_orders").fetchone()[0]
            assert total <= 20000
    finally:
        with connect() as conn:
            conn.execute("SELECT public.inventory_agent_admin_reset('disruption')")
