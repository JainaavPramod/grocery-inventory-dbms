"""
tests/test_api.py
Phase 4 — FastAPI Backend & Cross-Store Integration Tests using TestClient.
"""

from __future__ import annotations

import datetime
import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.db import get_mysql_conn
from backend.main import app

client = TestClient(app)


def test_health_check():
    res = client.get("/api/health")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert body["mysql"]["connected"] is True
    assert body["mongodb"]["connected"] is True


def test_master_data_endpoints():
    # Products
    r_prod = client.get("/api/products")
    assert r_prod.status_code == 200
    products = r_prod.json()
    assert len(products) >= 20
    assert "usable_stock" in products[0]
    assert "on_order_qty" in products[0]
    assert "abc_class" in products[0]
    assert isinstance(products[0]["selling_price"], float)

    # Suppliers
    r_sup = client.get("/api/suppliers")
    assert r_sup.status_code == 200
    suppliers = r_sup.json()
    assert len(suppliers) >= 6
    assert any(s["is_license_expired"] for s in suppliers)
    assert any(s["expires_within_30_days"] for s in suppliers)

    active_sup = next(
        s for s in suppliers if s["status"] == "ACTIVE" and not s["is_license_expired"]
    )
    r_sp = client.get(f"/api/suppliers/{active_sup['supplier_id']}/products")
    assert r_sp.status_code == 200
    assert len(r_sp.json()["products"]) >= 1

    # Stock (FEFO ordered)
    r_stock = client.get("/api/stock")
    assert r_stock.status_code == 200
    stock = r_stock.json()
    assert len(stock) > 0
    expiries = [row["expiry_date"] for row in stock]
    assert expiries == sorted(expiries)
    assert all(row["quantity_remaining"] > 0 for row in stock)

    # Purchase Orders & Recent Sales & Suggestions
    r_pos = client.get("/api/purchase-orders")
    assert r_pos.status_code == 200
    assert len(r_pos.json()) > 0
    assert "items" in r_pos.json()[0]

    r_sales = client.get("/api/sales/recent")
    assert r_sales.status_code == 200
    assert len(r_sales.json()) > 0
    assert "items" in r_sales.json()[0]

    r_sug = client.get("/api/suggestions")
    assert r_sug.status_code == 200
    assert len(r_sug.json()) > 0


def test_analytics_and_audit_endpoints():
    # Supplier scorecard (MySQL + MongoDB market_prices)
    r_sc = client.get("/api/analytics/supplier-scorecard")
    assert r_sc.status_code == 200
    sc_body = r_sc.json()
    assert len(sc_body["scorecard"]) > 0
    assert len(sc_body["supplier_wastage"]) > 0
    assert any(row["pct_vs_mandi"] is not None for row in sc_body["scorecard"])

    # ABC-XYZ
    r_abc = client.get("/api/analytics/abc-xyz")
    assert r_abc.status_code == 200
    abc_body = r_abc.json()
    assert len(abc_body["products"]) >= 20
    assert len(abc_body["wastage_by_xyz"]) > 0

    # Profitability
    r_prof = client.get("/api/analytics/profitability")
    assert r_prof.status_code == 200
    prof_body = r_prof.json()
    assert len(prof_body["products"]) >= 20
    assert prof_body["store_summary"]["total_revenue"] > 0

    # Forecast accuracy
    r_fa = client.get("/api/analytics/forecast-accuracy")
    assert r_fa.status_code == 200
    fa_body = r_fa.json()
    assert len(fa_body["accuracy"]) > 0
    assert len(fa_body["forecast_runs"]) > 0
    assert all("_id" not in doc for doc in fa_body["forecast_runs"])

    # Forecast series for product 4 (Tomato)
    r_fs = client.get("/api/analytics/forecast-series/4")
    assert r_fs.status_code == 200
    fs_body = r_fs.json()
    assert len(fs_body["dates"]) == 42  # 28 past + 14 future
    assert any(v is not None for v in fs_body["gbm_qty"])
    assert any(v is not None for v in fs_body["seasonal_naive_qty"])

    # Markdown candidates
    r_md = client.get("/api/analytics/markdown-candidates")
    assert r_md.status_code == 200
    assert len(r_md.json()) > 0

    # Backtest JSON
    r_bt = client.get("/api/analytics/backtest")
    assert r_bt.status_code == 200
    bt_body = r_bt.json()
    assert "summary" in bt_body and "per_product" in bt_body

    # Audit log
    r_aud = client.get("/api/audit-log")
    assert r_aud.status_code == 200
    aud_docs = r_aud.json()
    assert len(aud_docs) > 0
    assert all("_id" not in d for d in aud_docs)


def test_po_expired_license_blocked():
    suppliers = client.get("/api/suppliers").json()
    expired_sup = next(s for s in suppliers if s["is_license_expired"])
    sup_id = expired_sup["supplier_id"]

    # Pick any product offered by this supplier (or product 1)
    sp_res = client.get(f"/api/suppliers/{sup_id}/products").json()["products"]
    product_id = sp_res[0]["product_id"] if sp_res else 1

    res = client.post(
        "/api/purchase-orders",
        json={
            "supplier_id": sup_id,
            "items": [{"product_id": product_id, "quantity_ordered": 10.0, "unit_price": 40.0}],
            "actor": "pytest_runner",
        },
    )
    assert res.status_code == 400
    assert "Supplier licence expired or supplier suspended" in res.json()["detail"]


def test_fefo_sale_split_and_rollback_and_wastage():
    # Create an isolated test product so existing seed batches do not interfere
    conn = get_mysql_conn()
    cur = conn.cursor(dictionary=True)
    cur.execute(
        "SELECT supplier_id FROM Supplier WHERE status = 'ACTIVE' AND license_valid_until >= CURDATE() LIMIT 1"
    )
    sup_id = cur.fetchone()["supplier_id"]
    cur.execute(
        "INSERT INTO Product (category, name, unit, shelf_life_days, selling_price) "
        "VALUES ('Fruit', %s, 'kg', 10, 100.00)",
        (f"Test FEFO Mango {datetime.datetime.now().timestamp()}",),
    )
    prod_id = cur.lastrowid
    cur.execute(
        "INSERT INTO SupplierProduct (supplier_id, product_id, agreed_price, min_order_qty) "
        "VALUES (%s, %s, 60.00, 1.00)",
        (sup_id, prod_id),
    )
    conn.commit()
    cur.close()
    conn.close()

    # 1. Create PO via API
    r_po = client.post(
        "/api/purchase-orders",
        json={
            "supplier_id": sup_id,
            "items": [{"product_id": prod_id, "quantity_ordered": 15.0}],
            "actor": "pytest_runner",
        },
    )
    assert r_po.status_code == 201
    po_item_id = r_po.json()["items"][0]["po_item_id"]

    today = datetime.date.today()
    # 2. Receive 2 batches with distinct expiry dates
    r_b1 = client.post(
        "/api/receipts",
        json={
            "po_item_id": po_item_id,
            "received_on": today.isoformat(),
            "expiry_date": (today + datetime.timedelta(days=2)).isoformat(),
            "quantity_received": 4.0,
            "quantity_rejected": 0.0,
            "quality_grade": "A",
            "actor": "pytest_runner",
        },
    )
    assert r_b1.status_code == 201
    batch_1 = r_b1.json()["batch_id"]

    r_b2 = client.post(
        "/api/receipts",
        json={
            "po_item_id": po_item_id,
            "received_on": today.isoformat(),
            "expiry_date": (today + datetime.timedelta(days=5)).isoformat(),
            "quantity_received": 6.0,
            "quantity_rejected": 0.0,
            "quality_grade": "A",
            "actor": "pytest_runner",
        },
    )
    assert r_b2.status_code == 201
    batch_2 = r_b2.json()["batch_id"]

    # 3. Sell 7 units -> must split 4 from batch_1 and 3 from batch_2 (FEFO)
    r_sale = client.post(
        "/api/sales",
        json={
            "payment_mode": "UPI",
            "actor": "pytest_runner",
            "items": [{"product_id": prod_id, "quantity": 7.0}],
        },
    )
    assert r_sale.status_code == 201
    allocs = r_sale.json()["allocations"]
    assert len(allocs) == 2
    assert allocs[0]["batch_id"] == batch_1 and allocs[0]["quantity"] == 4.0
    assert allocs[1]["batch_id"] == batch_2 and allocs[1]["quantity"] == 3.0

    # 4. Attempt multi-line sale where line 1 is valid (1.0) and line 2 fails (999.0) -> atomic rollback
    other_prod = next(p["product_id"] for p in client.get("/api/products").json() if p["product_id"] != prod_id)
    r_fail = client.post(
        "/api/sales",
        json={
            "payment_mode": "CASH",
            "actor": "pytest_runner",
            "items": [
                {"product_id": prod_id, "quantity": 1.0},
                {"product_id": other_prod, "quantity": 9999.0},
            ],
        },
    )
    assert r_fail.status_code == 400
    assert "Insufficient stock" in r_fail.json()["detail"]

    # Confirm batch_2 still has 3.0 remaining (line 1 rolled back cleanly)
    stock = client.get("/api/stock").json()
    b2_row = next(r for r in stock if r["batch_id"] == batch_2)
    assert b2_row["quantity_remaining"] == 3.0

    # 5. Wastage guard check (excessive -> 400; valid -> 201)
    r_w_fail = client.post(
        "/api/wastage",
        json={"batch_id": batch_2, "quantity": 10.0, "reason": "DAMAGED", "actor": "pytest_runner"},
    )
    assert r_w_fail.status_code == 400
    assert "Wastage quantity exceeds remaining stock" in r_w_fail.json()["detail"]

    r_w_ok = client.post(
        "/api/wastage",
        json={"batch_id": batch_2, "quantity": 1.0, "reason": "SPOILED", "actor": "pytest_runner"},
    )
    assert r_w_ok.status_code == 201
    assert r_w_ok.json()["quantity_remaining"] == 2.0

    # 6. ExpireBatches on-demand endpoint
    r_exp = client.post("/api/wastage/expire-now", json={"actor": "pytest_runner"})
    assert r_exp.status_code == 200
    assert "newly_expired_batches" in r_exp.json()


def test_suggestion_approve_atomic():
    sugs = client.get("/api/suggestions").json()
    pending = [s for s in sugs if s["status"] == "PENDING"]
    assert len(pending) > 0
    sid = pending[0]["suggestion_id"]

    r_app = client.post(f"/api/suggestions/{sid}/approve", json={"actor": "pytest_runner"})
    assert r_app.status_code == 200
    body = r_app.json()
    assert body["status"] == "APPROVED"
    assert body["po_id"] is not None

    # Verify PO exists via GET /api/purchase-orders
    pos = client.get("/api/purchase-orders").json()
    assert any(po["po_id"] == body["po_id"] for po in pos)

    # Re-approving must fail with HTTP 400 'Already decided'
    r_dup = client.post(f"/api/suggestions/{sid}/approve", json={"actor": "pytest_runner"})
    assert r_dup.status_code == 400
    assert "Already decided" in r_dup.json()["detail"]

    # Test reject on another PENDING suggestion if available
    if len(pending) > 1:
        sid2 = pending[1]["suggestion_id"]
        r_rej = client.post(f"/api/suggestions/{sid2}/reject", json={"actor": "pytest_runner"})
        assert r_rej.status_code == 200
        assert r_rej.json()["status"] == "REJECTED"
        r_rej_dup = client.post(f"/api/suggestions/{sid2}/reject", json={"actor": "pytest_runner"})
        assert r_rej_dup.status_code == 400
        assert "Already decided" in r_rej_dup.json()["detail"]

    # Test on-demand suggestion regeneration
    r_gen = client.post("/api/suggestions/generate", json={"model": "gbm", "review_days": 2, "actor": "pytest_runner"})
    assert r_gen.status_code == 200
    assert r_gen.json()["pending_count"] > 0


def test_login_endpoints():
    for username, expected_role in [
        ("staff", "Staff"),
        ("manager", "Manager"),
        ("owner", "Owner"),
        (" Manager ", "Manager"),
        ("OWNER", "Owner"),
    ]:
        res = client.post(
            "/api/login",
            json={"username": username, "password": username.strip().lower()},
        )
        assert res.status_code == 200
        assert res.json() == {"role": expected_role, "username": username.strip().lower()}

    # Invalid password for valid role
    bad_pw = client.post("/api/login", json={"username": "staff", "password": "wrong"})
    assert bad_pw.status_code == 401

    # Case-sensitive / uppercase password mismatch
    upper_pw = client.post("/api/login", json={"username": "manager", "password": "Manager"})
    assert upper_pw.status_code == 401

    # Unknown username
    bad_user = client.post("/api/login", json={"username": "admin", "password": "admin"})
    assert bad_user.status_code == 401


def test_frontend_static_routes():
    r_root = client.get("/")
    assert r_root.status_code == 200
    assert "text/html" in r_root.headers.get("content-type", "")
    assert "/static/styles.css" in r_root.text
    assert "/static/app.js" in r_root.text
    assert 'id="login-screen"' in r_root.text
    assert 'id="app-shell"' in r_root.text
    assert 'id="actor-select"' not in r_root.text

    r_css = client.get("/static/styles.css")
    assert r_css.status_code == 200

    r_js = client.get("/static/app.js")
    assert r_js.status_code == 200

    r_docs = client.get("/docs")
    assert r_docs.status_code == 200
