"""
tests/test_db_objects.py
Verifies key MySQL schema objects in grocery_db:
  1. trg_po_license_check blocks a PO for an expired-licence supplier
  2. SellProduct splits a sale across two batches in FEFO order and rolls back on insufficient stock
  3. trg_wastage_guard blocks wastage exceeding quantity_remaining
  4. ExpireBatches writes off expired batches without MySQL Error 1442
  5. ApproveSuggestion atomically creates PO + POItem and marks suggestion APPROVED
"""

import datetime
import ssl

for attr in ("PROTOCOL_TLSv1", "PROTOCOL_TLSv1_1", "PROTOCOL_TLSv1_2"):
    if not hasattr(ssl, attr):
        setattr(ssl, attr, getattr(ssl, "PROTOCOL_TLS", None))

import mysql.connector
import pytest


DB_CONFIG = dict(host="localhost", user="root", password="", database="grocery_db")


@pytest.fixture(scope="module")
def db():
    """Module-scoped connection; each test uses its own data via auto-increment."""
    conn = mysql.connector.connect(**DB_CONFIG)
    conn.autocommit = False
    yield conn
    conn.close()


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _insert_supplier(cur, *, license_valid_until=None, status="ACTIVE",
                     lead_time_days=2, name=None):
    if license_valid_until is None:
        license_valid_until = datetime.date.today() + datetime.timedelta(days=365)
    if name is None:
        name = f"Supplier_{datetime.datetime.now().timestamp()}"
    cur.execute(
        "INSERT INTO Supplier (name, phone, location, license_no, "
        "license_valid_until, lead_time_days, status) "
        "VALUES (%s, '9999999999', 'TestCity', 'LIC001', %s, %s, %s)",
        (name, license_valid_until, lead_time_days, status),
    )
    return cur.lastrowid


def _insert_product(cur, *, shelf_life_days=10, selling_price=50.00, name=None):
    if name is None:
        name = f"Product_{datetime.datetime.now().timestamp()}"
    cur.execute(
        "INSERT INTO Product (category, name, unit, shelf_life_days, selling_price) "
        "VALUES ('Fruit', %s, 'kg', %s, %s)",
        (name, shelf_life_days, selling_price),
    )
    return cur.lastrowid


def _insert_supplier_product(cur, supplier_id, product_id, price=30.00, moq=1):
    cur.execute(
        "INSERT INTO SupplierProduct (supplier_id, product_id, agreed_price, min_order_qty) "
        "VALUES (%s, %s, %s, %s)",
        (supplier_id, product_id, price, moq),
    )


def _insert_po(cur, supplier_id, *, status="RECEIVED"):
    cur.execute(
        "INSERT INTO PurchaseOrder (supplier_id, expected_date, status) "
        "VALUES (%s, CURDATE() + INTERVAL 5 DAY, %s)",
        (supplier_id, status),
    )
    return cur.lastrowid


def _insert_po_item(cur, po_id, product_id, qty=100, price=30.00):
    cur.execute(
        "INSERT INTO PurchaseOrderItem (po_id, product_id, quantity_ordered, "
        "quantity_received, unit_price) VALUES (%s, %s, %s, %s, %s)",
        (po_id, product_id, qty, qty, price),
    )
    return cur.lastrowid


def _insert_batch(cur, po_item_id, qty=50, *, expiry_date=None,
                  received_on=None, quality_grade="A", unit_cost=30.00,
                  rejected=0):
    if received_on is None:
        received_on = datetime.date.today()
    cur.execute(
        "INSERT INTO StockBatch (po_item_id, received_on, expiry_date, "
        "quantity_received, quantity_rejected, unit_cost, quality_grade) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (po_item_id, received_on, expiry_date, qty, rejected, unit_cost,
         quality_grade),
    )
    return cur.lastrowid


def _remaining(cur, batch_id):
    cur.execute("SELECT quantity_remaining FROM StockBatch WHERE batch_id = %s",
                (batch_id,))
    return cur.fetchone()[0]


# ---------------------------------------------------------------------------
# 1. trg_po_license_check
# ---------------------------------------------------------------------------

def test_po_license_check(db):
    """PO for a supplier with an expired licence must be blocked."""
    cur = db.cursor()
    try:
        expired = datetime.date.today() - datetime.timedelta(days=1)
        sup_id = _insert_supplier(cur, license_valid_until=expired)
        db.commit()

        with pytest.raises(mysql.connector.errors.DatabaseError) as exc_info:
            cur.execute(
                "INSERT INTO PurchaseOrder (supplier_id, expected_date) "
                "VALUES (%s, CURDATE() + INTERVAL 5 DAY)",
                (sup_id,),
            )
        assert exc_info.value.errno == 1644  # SIGNAL SQLSTATE '45000'
        db.rollback()
    finally:
        cur.close()


# ---------------------------------------------------------------------------
# 2. SellProduct — FEFO split + rollback on insufficient stock
# ---------------------------------------------------------------------------

def test_sell_product_fefo_and_rollback(db):
    """SellProduct should split a sale across two batches in FEFO order,
       and SIGNAL (not silently succeed) when stock is insufficient.
       The caller manages the transaction, so a rollback restores stock."""
    cur = db.cursor()
    try:
        # setup
        sup_id = _insert_supplier(cur)
        prod_id = _insert_product(cur)
        _insert_supplier_product(cur, sup_id, prod_id)
        po_id = _insert_po(cur, sup_id)
        poi_id = _insert_po_item(cur, po_id, prod_id)
        db.commit()

        today = datetime.date.today()
        # Batch A expires sooner (FEFO = sell first)
        batch_a = _insert_batch(cur, poi_id, qty=20,
                                expiry_date=today + datetime.timedelta(days=3))
        # Batch B expires later
        batch_b = _insert_batch(cur, poi_id, qty=30,
                                expiry_date=today + datetime.timedelta(days=7))
        db.commit()

        # --- successful FEFO sale spanning both batches ---
        cur.execute(
            "INSERT INTO Sale (payment_mode) VALUES ('CASH')")
        sale_id = cur.lastrowid
        cur.execute("CALL SellProduct(%s, %s, %s, %s)",
                    (sale_id, prod_id, 35, 50.00))
        db.commit()

        # batch A (20 units) should be fully consumed; batch B should lose 15
        assert _remaining(cur, batch_a) == 0
        assert _remaining(cur, batch_b) == 15

        # --- insufficient stock: sale for 20 more should fail (only 15 left) ---
        cur.execute(
            "INSERT INTO Sale (payment_mode) VALUES ('UPI')")
        sale_id2 = cur.lastrowid

        with pytest.raises(mysql.connector.errors.DatabaseError) as exc_info:
            cur.execute("CALL SellProduct(%s, %s, %s, %s)",
                        (sale_id2, prod_id, 20, 50.00))
        assert exc_info.value.errno == 1644

        # Caller-managed rollback: stock must be restored
        db.rollback()
        assert _remaining(cur, batch_b) == 15
    finally:
        cur.close()


# ---------------------------------------------------------------------------
# 3. trg_wastage_guard
# ---------------------------------------------------------------------------

def test_wastage_guard(db):
    """Wastage entry exceeding quantity_remaining must be blocked."""
    cur = db.cursor()
    try:
        sup_id = _insert_supplier(cur)
        prod_id = _insert_product(cur)
        po_id = _insert_po(cur, sup_id)
        poi_id = _insert_po_item(cur, po_id, prod_id)
        batch_id = _insert_batch(cur, poi_id, qty=10,
                                 expiry_date=datetime.date.today()
                                 + datetime.timedelta(days=5))
        db.commit()

        with pytest.raises(mysql.connector.errors.DatabaseError) as exc_info:
            cur.execute(
                "INSERT INTO WastageLog (batch_id, quantity, reason) "
                "VALUES (%s, %s, 'DAMAGED')",
                (batch_id, 15),  # 15 > 10 remaining
            )
        assert exc_info.value.errno == 1644
        db.rollback()

        # legitimate wastage should succeed
        cur.execute(
            "INSERT INTO WastageLog (batch_id, quantity, reason) "
            "VALUES (%s, %s, 'DAMAGED')",
            (batch_id, 5),
        )
        db.commit()
        assert _remaining(cur, batch_id) == 5
    finally:
        cur.close()


# ---------------------------------------------------------------------------
# 4. ExpireBatches — no Error 1442
# ---------------------------------------------------------------------------

def test_expire_batches(db):
    """ExpireBatches should write off expired batches without Error 1442."""
    cur = db.cursor()
    try:
        sup_id = _insert_supplier(cur)
        prod_id = _insert_product(cur)
        po_id = _insert_po(cur, sup_id)
        poi_id = _insert_po_item(cur, po_id, prod_id)

        # batch that expired yesterday
        yesterday = datetime.date.today() - datetime.timedelta(days=1)
        batch_id = _insert_batch(cur, poi_id, qty=25,
                                 expiry_date=yesterday,
                                 received_on=yesterday
                                 - datetime.timedelta(days=5))
        db.commit()

        # should NOT raise Error 1442
        cur.execute("CALL ExpireBatches()")
        db.commit()

        cur.execute(
            "SELECT quantity, reason FROM WastageLog WHERE batch_id = %s",
            (batch_id,),
        )
        row = cur.fetchone()
        assert row is not None, "ExpireBatches did not create a WastageLog entry"
        assert float(row[0]) == 25
        assert row[1] == "EXPIRED"
        assert _remaining(cur, batch_id) == 0
    finally:
        cur.close()


# ---------------------------------------------------------------------------
# 5. ApproveSuggestion — atomic PO creation
# ---------------------------------------------------------------------------

def test_approve_suggestion(db):
    """ApproveSuggestion must atomically create PO + POItem, mark APPROVED."""
    cur = db.cursor()
    try:
        sup_id = _insert_supplier(cur, lead_time_days=3)
        prod_id = _insert_product(cur)
        _insert_supplier_product(cur, sup_id, prod_id, price=25.00)
        db.commit()

        # We also need at least one StockBatch to populate SupplierScoreView
        # for the supplier to be eligible, but ApproveSuggestion only reads
        # Supplier/SupplierProduct, so we just create the suggestion directly.
        cur.execute(
            "INSERT INTO ReorderSuggestion "
            "(product_id, supplier_id, suggested_qty, status) "
            "VALUES (%s, %s, %s, 'PENDING')",
            (prod_id, sup_id, 100),
        )
        sug_id = cur.lastrowid
        db.commit()

        cur.execute("CALL ApproveSuggestion(%s)", (sug_id,))
        # ApproveSuggestion manages its own transaction (COMMIT inside).
        # Consume any remaining result sets from CALL.
        try:
            while cur.nextset():
                pass
        except Exception:
            pass

        # Verify suggestion is APPROVED with a po_id
        cur.execute(
            "SELECT status, po_id FROM ReorderSuggestion "
            "WHERE suggestion_id = %s", (sug_id,),
        )
        row = cur.fetchone()
        assert row[0] == "APPROVED"
        po_id = row[1]
        assert po_id is not None

        # Verify PurchaseOrder exists with status SENT
        cur.execute(
            "SELECT supplier_id, status FROM PurchaseOrder WHERE po_id = %s",
            (po_id,),
        )
        po_row = cur.fetchone()
        assert po_row[0] == sup_id
        assert po_row[1] == "SENT"

        # Verify PurchaseOrderItem
        cur.execute(
            "SELECT product_id, quantity_ordered, unit_price "
            "FROM PurchaseOrderItem WHERE po_id = %s",
            (po_id,),
        )
        poi_row = cur.fetchone()
        assert poi_row[0] == prod_id
        assert float(poi_row[1]) == 100
        assert float(poi_row[2]) == 25.00
    finally:
        cur.close()
