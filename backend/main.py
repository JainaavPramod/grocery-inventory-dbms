"""
backend/main.py
Phase 4 — FastAPI Backend, Cross-Store Analytics & Audit Logging.
"""

from __future__ import annotations

import datetime
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Literal

from fastapi import Body, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend.db import (
    ROOT_DIR,
    get_mongo_db,
    get_mysql_conn,
    log_audit,
    mysql_cursor,
    to_jsonable,
)
import mysql.connector

app = FastAPI(
    title="Grocery Store Inventory Management and Analysis System",
    description="Perishable-aware grocery supply chain API backed by MySQL 8 and MongoDB.",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"
if FRONTEND_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")


@app.get("/", include_in_schema=False)
def serve_dashboard():
    """Serve the single-page HTML/JS dashboard without shadowing /api/* or /docs."""
    return FileResponse(FRONTEND_DIR / "index.html")


# ---------------------------------------------------------------------------
# Exception Handling
# ---------------------------------------------------------------------------

def raise_mysql_http_error(err: mysql.connector.Error) -> None:
    """Translate MySQL SQLSTATE 45000 / constraint errors into clean HTTP responses."""
    if err.sqlstate == "45000" or err.errno == 1644:
        raise HTTPException(status_code=400, detail=err.msg)
    if err.errno in (1451, 1452, 1062, 1264, 3819):
        raise HTTPException(status_code=400, detail=err.msg)
    raise HTTPException(status_code=500, detail=f"Database error: {err.msg}")


@app.exception_handler(mysql.connector.Error)
async def mysql_exception_handler(_request, exc: mysql.connector.Error):
    if exc.sqlstate == "45000" or exc.errno == 1644:
        return JSONResponse(status_code=400, content={"detail": exc.msg})
    if exc.errno in (1451, 1452, 1062, 1264, 3819):
        return JSONResponse(status_code=400, content={"detail": exc.msg})
    return JSONResponse(status_code=500, content={"detail": f"Database error: {exc.msg}"})


# ---------------------------------------------------------------------------
# Pydantic Request Models
# ---------------------------------------------------------------------------

class PurchaseOrderItemCreate(BaseModel):
    product_id: int
    quantity_ordered: float = Field(..., gt=0)
    unit_price: float | None = Field(default=None, gt=0)


class PurchaseOrderCreate(BaseModel):
    supplier_id: int
    expected_date: datetime.date | None = None
    status: Literal["DRAFT", "SENT"] = "SENT"
    items: list[PurchaseOrderItemCreate] = Field(..., min_length=1)
    actor: str = "Manager"


class ReceiptCreate(BaseModel):
    po_item_id: int
    received_on: datetime.date | None = None
    expiry_date: datetime.date | None = None
    quantity_received: float = Field(..., gt=0)
    quantity_rejected: float = Field(default=0.0, ge=0)
    unit_cost: float | None = Field(default=None, gt=0)
    quality_grade: Literal["A", "B", "C"] = "A"
    actor: str = "Staff"


class SaleLineCreate(BaseModel):
    product_id: int
    quantity: float = Field(..., gt=0)
    unit_price: float | None = Field(default=None, gt=0)


class SaleCreate(BaseModel):
    payment_mode: Literal["CASH", "UPI", "CARD"] = "UPI"
    actor: str = "Staff"
    items: list[SaleLineCreate] = Field(..., min_length=1)


class WastageCreate(BaseModel):
    batch_id: int
    quantity: float = Field(..., gt=0)
    reason: Literal["SPOILED", "DAMAGED"] = "SPOILED"
    actor: str = "Staff"


class ActorBody(BaseModel):
    actor: str = "Manager"


class GenerateSuggestionsRequest(BaseModel):
    model: str = "gbm"
    review_days: int = Field(default=2, ge=1, le=30)
    actor: str = "Manager"


class LoginRequest(BaseModel):
    username: str
    password: str


ROLE_CREDENTIALS: dict[str, tuple[str, str]] = {
    "staff": ("staff", "Staff"),
    "manager": ("manager", "Manager"),
    "owner": ("owner", "Owner"),
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def resolve_actor(payload_actor: str, x_actor: str | None) -> str:
    """Prefer explicit X-Actor request header when present; otherwise use body actor."""
    if x_actor and x_actor.strip():
        return x_actor.strip()
    return payload_actor


@app.post("/api/login")
def login(payload: LoginRequest):
    """Validate lightweight role credentials and return normalized role metadata."""
    username = payload.username.strip().lower()
    entry = ROLE_CREDENTIALS.get(username)
    if not entry:
        raise HTTPException(status_code=401, detail="Invalid username or password")
    expected_password, role = entry
    if payload.password != expected_password:
        raise HTTPException(status_code=401, detail="Invalid password for selected role")
    return {"role": role, "username": username}

def _consume_proc_results(cur) -> None:
    """Drain any unread result sets returned by a MySQL CALL statement."""
    try:
        if getattr(cur, "with_rows", False):
            cur.fetchall()
        while cur.nextset():
            if getattr(cur, "with_rows", False):
                cur.fetchall()
    except mysql.connector.Error:
        pass


# ---------------------------------------------------------------------------
# 1. Master Data & Stock
# ---------------------------------------------------------------------------

@app.get("/api/health")
def health_check():
    """Verify live MySQL and MongoDB connectivity."""
    try:
        with mysql_cursor() as (_conn, cur):
            cur.execute("SELECT 1 AS ok, DATABASE() AS db_name")
            mysql_row = cur.fetchone()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"MySQL unavailable: {exc}")

    try:
        mongo_db = get_mongo_db()
        mongo_db.command("ping")
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"MongoDB unavailable: {exc}")

    return {
        "status": "ok",
        "mysql": {"connected": True, "database": mysql_row["db_name"]},
        "mongodb": {"connected": True, "database": mongo_db.name},
    }


@app.get("/api/products")
def list_products():
    """List products with usable_stock, on_order_qty, and ABC-XYZ class."""
    with mysql_cursor() as (_conn, cur):
        cur.execute(
            """
            SELECT p.product_id, p.category, p.name, p.unit,
                   p.shelf_life_days, p.selling_price,
                   usable_stock(p.product_id) AS usable_stock,
                   on_order_qty(p.product_id) AS on_order_qty,
                   COALESCE(pc.abc_class, 'C') AS abc_class,
                   COALESCE(pc.xyz_class, 'Z') AS xyz_class,
                   COALESCE(pc.revenue, 0) AS revenue_90d,
                   pc.cv
            FROM Product p
            LEFT JOIN ProductClassView pc ON pc.product_id = p.product_id
            ORDER BY p.product_id
            """
        )
        rows = cur.fetchall()
    return to_jsonable(rows)


@app.get("/api/suppliers")
def list_suppliers():
    """List all suppliers, flagging expired and expiring-within-30-days licences."""
    with mysql_cursor() as (_conn, cur):
        cur.execute(
            """
            SELECT supplier_id, name, phone, location, license_no,
                   license_valid_until, lead_time_days, status,
                   DATEDIFF(license_valid_until, CURDATE()) AS license_days_remaining,
                   (license_valid_until < CURDATE()) AS is_license_expired,
                   (license_valid_until >= CURDATE()
                    AND license_valid_until <= CURDATE() + INTERVAL 30 DAY) AS expires_within_30_days
            FROM Supplier
            ORDER BY supplier_id
            """
        )
        rows = cur.fetchall()
    for r in rows:
        r["is_license_expired"] = bool(r["is_license_expired"])
        r["expires_within_30_days"] = bool(r["expires_within_30_days"])
    return to_jsonable(rows)


@app.get("/api/suppliers/{supplier_id}/products")
def list_supplier_products(supplier_id: int):
    """List products offered by a supplier from SupplierProduct."""
    with mysql_cursor() as (_conn, cur):
        cur.execute(
            "SELECT supplier_id, name, status FROM Supplier WHERE supplier_id = %s",
            (supplier_id,),
        )
        sup = cur.fetchone()
        if not sup:
            raise HTTPException(status_code=404, detail=f"Supplier {supplier_id} not found")

        cur.execute(
            """
            SELECT sp.supplier_id, sp.product_id, p.name AS product_name,
                   p.category, p.unit, p.shelf_life_days, p.selling_price,
                   sp.agreed_price, sp.min_order_qty
            FROM SupplierProduct sp
            JOIN Product p ON p.product_id = sp.product_id
            WHERE sp.supplier_id = %s
            ORDER BY p.product_id
            """,
            (supplier_id,),
        )
        items = cur.fetchall()
    return to_jsonable({"supplier": sup, "products": items})


@app.get("/api/stock")
def list_active_stock():
    """List active batches from StockView (quantity_remaining > 0) ordered by expiry_date ASC."""
    with mysql_cursor() as (_conn, cur):
        cur.execute(
            """
            SELECT sv.batch_id, sv.product_id, sv.product_name,
                   p.category, p.unit, p.selling_price,
                   sv.supplier_id, sup.name AS supplier_name,
                   sv.received_on, sv.expiry_date, sv.days_to_expiry,
                   sv.quantity_remaining, sv.quality_grade, sb.unit_cost
            FROM StockView sv
            JOIN StockBatch sb ON sb.batch_id = sv.batch_id
            JOIN Product p ON p.product_id = sv.product_id
            JOIN Supplier sup ON sup.supplier_id = sv.supplier_id
            WHERE sv.quantity_remaining > 0
            ORDER BY sv.expiry_date ASC, sv.batch_id ASC
            """
        )
        rows = cur.fetchall()
    return to_jsonable(rows)


# ---------------------------------------------------------------------------
# 2. Procurement & Receiving
# ---------------------------------------------------------------------------

@app.get("/api/purchase-orders")
def list_purchase_orders(limit: int = 100):
    """List PO headers with supplier name, item counts, and line items."""
    with mysql_cursor() as (_conn, cur):
        cur.execute(
            """
            SELECT po.po_id, po.supplier_id, sup.name AS supplier_name,
                   po.order_date, po.expected_date, po.status,
                   COUNT(poi.po_item_id) AS item_count,
                   COALESCE(SUM(poi.quantity_ordered), 0) AS total_ordered_qty,
                   COALESCE(SUM(poi.quantity_received), 0) AS total_received_qty,
                   COALESCE(SUM(poi.quantity_ordered * poi.unit_price), 0) AS total_amount
            FROM PurchaseOrder po
            JOIN Supplier sup ON sup.supplier_id = po.supplier_id
            LEFT JOIN PurchaseOrderItem poi ON poi.po_id = po.po_id
            GROUP BY po.po_id, po.supplier_id, sup.name, po.order_date, po.expected_date, po.status
            ORDER BY po.po_id DESC
            LIMIT %s
            """,
            (limit,),
        )
        orders = cur.fetchall()
        if not orders:
            return []

        po_ids = [o["po_id"] for o in orders]
        placeholders = ",".join(["%s"] * len(po_ids))
        cur.execute(
            f"""
            SELECT poi.po_item_id, poi.po_id, poi.product_id,
                   p.name AS product_name, p.category, p.unit,
                   poi.quantity_ordered, poi.quantity_received, poi.unit_price
            FROM PurchaseOrderItem poi
            JOIN Product p ON p.product_id = poi.product_id
            WHERE poi.po_id IN ({placeholders})
            ORDER BY poi.po_id DESC, poi.po_item_id ASC
            """,
            tuple(po_ids),
        )
        items = cur.fetchall()

    items_by_po: dict[int, list[dict]] = {o["po_id"]: [] for o in orders}
    for it in items:
        items_by_po[it["po_id"]].append(it)
    for o in orders:
        o["items"] = items_by_po.get(o["po_id"], [])

    return to_jsonable(orders)


@app.post("/api/purchase-orders", status_code=201)
def create_purchase_order(
    payload: PurchaseOrderCreate,
    x_actor: str | None = Header(default=None, alias="X-Actor"),
):
    """Create PurchaseOrder + PurchaseOrderItem rows in one transaction; trg_po_license_check enforces licence."""
    conn = get_mysql_conn()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            "SELECT supplier_id, name, lead_time_days FROM Supplier WHERE supplier_id = %s",
            (payload.supplier_id,),
        )
        sup = cur.fetchone()
        if not sup:
            conn.rollback()
            raise HTTPException(status_code=404, detail=f"Supplier {payload.supplier_id} not found")

        expected_date = payload.expected_date or (
            datetime.date.today() + datetime.timedelta(days=int(sup["lead_time_days"]))
        )

        cur.execute(
            """
            INSERT INTO PurchaseOrder (supplier_id, expected_date, status)
            VALUES (%s, %s, %s)
            """,
            (payload.supplier_id, expected_date, payload.status),
        )
        po_id = cur.lastrowid

        cur.execute(
            "SELECT product_id, agreed_price FROM SupplierProduct WHERE supplier_id = %s",
            (payload.supplier_id,),
        )
        agreed_map = {r["product_id"]: float(r["agreed_price"]) for r in cur.fetchall()}

        inserted_items = []
        for item in payload.items:
            unit_price = item.unit_price
            if unit_price is None:
                if item.product_id not in agreed_map:
                    conn.rollback()
                    raise HTTPException(
                        status_code=400,
                        detail=f"Product {item.product_id} has no SupplierProduct entry for supplier {payload.supplier_id} and no unit_price was provided",
                    )
                unit_price = agreed_map[item.product_id]

            cur.execute(
                """
                INSERT INTO PurchaseOrderItem (po_id, product_id, quantity_ordered, unit_price)
                VALUES (%s, %s, %s, %s)
                """,
                (po_id, item.product_id, item.quantity_ordered, unit_price),
            )
            inserted_items.append(
                {
                    "po_item_id": cur.lastrowid,
                    "product_id": item.product_id,
                    "quantity_ordered": item.quantity_ordered,
                    "unit_price": unit_price,
                }
            )

        conn.commit()
    except mysql.connector.Error as err:
        conn.rollback()
        raise_mysql_http_error(err)
    except HTTPException:
        raise
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()

    log_audit(
        actor=resolve_actor(payload.actor, x_actor),
        action="PO_CREATED",
        entity="PurchaseOrder",
        entity_id=po_id,
        details={
            "supplier_id": payload.supplier_id,
            "expected_date": expected_date.isoformat(),
            "status": payload.status,
            "items": inserted_items,
        },
    )

    return to_jsonable(
        {
            "po_id": po_id,
            "supplier_id": payload.supplier_id,
            "expected_date": expected_date,
            "status": payload.status,
            "items": inserted_items,
        }
    )


@app.post("/api/receipts", status_code=201)
def receive_stock_batch(
    payload: ReceiptCreate,
    x_actor: str | None = Header(default=None, alias="X-Actor"),
):
    """Receive goods against a PurchaseOrderItem into StockBatch (triggers compute expiry & PO status)."""
    received_on = payload.received_on or datetime.date.today()
    conn = get_mysql_conn()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """
            SELECT poi.po_item_id, poi.po_id, poi.product_id, poi.unit_price, po.supplier_id
            FROM PurchaseOrderItem poi
            JOIN PurchaseOrder po ON po.po_id = poi.po_id
            WHERE poi.po_item_id = %s
            """,
            (payload.po_item_id,),
        )
        poi = cur.fetchone()
        if not poi:
            conn.rollback()
            raise HTTPException(status_code=404, detail=f"PurchaseOrderItem {payload.po_item_id} not found")

        unit_cost = payload.unit_cost if payload.unit_cost is not None else float(poi["unit_price"])

        cur.execute(
            """
            INSERT INTO StockBatch
              (po_item_id, received_on, expiry_date, quantity_received,
               quantity_rejected, unit_cost, quality_grade)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (
                payload.po_item_id,
                received_on,
                payload.expiry_date,
                payload.quantity_received,
                payload.quantity_rejected,
                unit_cost,
                payload.quality_grade,
            ),
        )
        batch_id = cur.lastrowid
        conn.commit()

        cur.execute(
            """
            SELECT sb.batch_id, sb.po_item_id, poi.po_id, poi.product_id, p.name AS product_name,
                   sb.received_on, sb.expiry_date, sb.quantity_received, sb.quantity_rejected,
                   sb.quantity_remaining, sb.unit_cost, sb.quality_grade,
                   po.status AS po_status
            FROM StockBatch sb
            JOIN PurchaseOrderItem poi ON poi.po_item_id = sb.po_item_id
            JOIN PurchaseOrder po ON po.po_id = poi.po_id
            JOIN Product p ON p.product_id = poi.product_id
            WHERE sb.batch_id = %s
            """,
            (batch_id,),
        )
        batch = cur.fetchone()
    except mysql.connector.Error as err:
        conn.rollback()
        raise_mysql_http_error(err)
    except HTTPException:
        raise
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()

    log_audit(
        actor=resolve_actor(payload.actor, x_actor),
        action="BATCH_RECEIVED",
        entity="StockBatch",
        entity_id=batch_id,
        details={
            "po_id": poi["po_id"],
            "po_item_id": payload.po_item_id,
            "product_id": poi["product_id"],
            "supplier_id": poi["supplier_id"],
            "quantity_received": payload.quantity_received,
            "quantity_rejected": payload.quantity_rejected,
            "quality_grade": payload.quality_grade,
            "unit_cost": unit_cost,
            "expiry_date": batch["expiry_date"],
            "po_status": batch["po_status"],
        },
    )

    return to_jsonable(batch)


# ---------------------------------------------------------------------------
# 3. FEFO Billing & Wastage
# ---------------------------------------------------------------------------

@app.post("/api/sales", status_code=201)
def create_sale(
    payload: SaleCreate,
    x_actor: str | None = Header(default=None, alias="X-Actor"),
):
    """Execute a multi-line FEFO sale in a single atomic MySQL transaction via SellProduct."""
    conn = get_mysql_conn()
    cur = conn.cursor(dictionary=True)
    try:
        product_ids = list({item.product_id for item in payload.items})
        placeholders = ",".join(["%s"] * len(product_ids))
        cur.execute(
            f"SELECT product_id, name, selling_price FROM Product WHERE product_id IN ({placeholders})",
            tuple(product_ids),
        )
        prod_map = {r["product_id"]: r for r in cur.fetchall()}
        for pid in product_ids:
            if pid not in prod_map:
                conn.rollback()
                raise HTTPException(status_code=404, detail=f"Product {pid} not found")

        cur.execute(
            "INSERT INTO Sale (payment_mode) VALUES (%s)",
            (payload.payment_mode,),
        )
        sale_id = cur.lastrowid

        for item in payload.items:
            price = (
                item.unit_price
                if item.unit_price is not None
                else float(prod_map[item.product_id]["selling_price"])
            )
            cur.execute(
                "CALL SellProduct(%s, %s, %s, %s)",
                (sale_id, item.product_id, item.quantity, price),
            )
            _consume_proc_results(cur)

        conn.commit()

        cur.execute(
            """
            SELECT si.sale_item_id, si.sale_id, si.batch_id, poi.product_id,
                   p.name AS product_name, p.unit, sb.expiry_date,
                   si.quantity, si.unit_price,
                   (si.quantity * si.unit_price) AS line_total
            FROM SaleItem si
            JOIN StockBatch sb ON sb.batch_id = si.batch_id
            JOIN PurchaseOrderItem poi ON poi.po_item_id = sb.po_item_id
            JOIN Product p ON p.product_id = poi.product_id
            WHERE si.sale_id = %s
            ORDER BY si.sale_item_id ASC
            """,
            (sale_id,),
        )
        allocations = cur.fetchall()

        cur.execute(
            "SELECT sale_id, sold_at, payment_mode FROM Sale WHERE sale_id = %s",
            (sale_id,),
        )
        sale_hdr = cur.fetchone()
    except mysql.connector.Error as err:
        conn.rollback()
        raise_mysql_http_error(err)
    except HTTPException:
        raise
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()

    total_amount = round(sum(float(a["line_total"]) for a in allocations), 2)
    log_audit(
        actor=resolve_actor(payload.actor, x_actor),
        action="SALE_COMPLETED",
        entity="Sale",
        entity_id=sale_id,
        details={
            "payment_mode": payload.payment_mode,
            "total_amount": total_amount,
            "batch_allocations": len(allocations),
            "items": [
                {
                    "product_id": a["product_id"],
                    "batch_id": a["batch_id"],
                    "quantity": a["quantity"],
                }
                for a in allocations
            ],
        },
    )

    return to_jsonable(
        {
            "sale_id": sale_id,
            "sold_at": sale_hdr["sold_at"],
            "payment_mode": sale_hdr["payment_mode"],
            "total_amount": total_amount,
            "allocations": allocations,
        }
    )


@app.get("/api/sales/recent")
def list_recent_sales(limit: int = 25):
    """Return recent sales with line-item batch allocations from SaleDetailView."""
    with mysql_cursor() as (_conn, cur):
        cur.execute(
            """
            SELECT sale_id, sold_at, payment_mode
            FROM Sale
            ORDER BY sold_at DESC, sale_id DESC
            LIMIT %s
            """,
            (limit,),
        )
        sales = cur.fetchall()
        if not sales:
            return []

        sale_ids = [s["sale_id"] for s in sales]
        placeholders = ",".join(["%s"] * len(sale_ids))
        cur.execute(
            f"""
            SELECT sale_id, sold_at, batch_id, product_id, product_name,
                   category, supplier_id, supplier_name,
                   quantity, unit_price, line_total
            FROM SaleDetailView
            WHERE sale_id IN ({placeholders})
            ORDER BY sale_id DESC, batch_id ASC
            """,
            tuple(sale_ids),
        )
        lines = cur.fetchall()

    by_sale: dict[int, list[dict]] = {s["sale_id"]: [] for s in sales}
    for ln in lines:
        by_sale[ln["sale_id"]].append(ln)

    for s in sales:
        sale_lines = by_sale.get(s["sale_id"], [])
        s["items"] = sale_lines
        s["item_count"] = len(sale_lines)
        s["total_amount"] = round(sum(float(x["line_total"]) for x in sale_lines), 2)

    return to_jsonable(sales)


@app.post("/api/wastage", status_code=201)
def log_manual_wastage(
    payload: WastageCreate,
    x_actor: str | None = Header(default=None, alias="X-Actor"),
):
    """Log a manual SPOILED or DAMAGED write-off into WastageLog (guarded by trg_wastage_guard)."""
    conn = get_mysql_conn()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """
            SELECT sb.batch_id, poi.product_id, p.name AS product_name
            FROM StockBatch sb
            JOIN PurchaseOrderItem poi ON poi.po_item_id = sb.po_item_id
            JOIN Product p ON p.product_id = poi.product_id
            WHERE sb.batch_id = %s
            """,
            (payload.batch_id,),
        )
        batch = cur.fetchone()
        if not batch:
            conn.rollback()
            raise HTTPException(status_code=404, detail=f"StockBatch {payload.batch_id} not found")

        cur.execute(
            "INSERT INTO WastageLog (batch_id, quantity, reason) VALUES (%s, %s, %s)",
            (payload.batch_id, payload.quantity, payload.reason),
        )
        wastage_id = cur.lastrowid
        conn.commit()

        cur.execute(
            "SELECT quantity_remaining FROM StockBatch WHERE batch_id = %s",
            (payload.batch_id,),
        )
        rem_row = cur.fetchone()
    except mysql.connector.Error as err:
        conn.rollback()
        raise_mysql_http_error(err)
    except HTTPException:
        raise
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()

    log_audit(
        actor=resolve_actor(payload.actor, x_actor),
        action="WASTAGE_LOGGED",
        entity="WastageLog",
        entity_id=wastage_id,
        details={
            "batch_id": payload.batch_id,
            "product_id": batch["product_id"],
            "product_name": batch["product_name"],
            "quantity": payload.quantity,
            "reason": payload.reason,
            "quantity_remaining_after": rem_row["quantity_remaining"],
        },
    )

    return to_jsonable(
        {
            "wastage_id": wastage_id,
            "batch_id": payload.batch_id,
            "product_id": batch["product_id"],
            "product_name": batch["product_name"],
            "quantity": payload.quantity,
            "reason": payload.reason,
            "quantity_remaining": rem_row["quantity_remaining"],
        }
    )


@app.post("/api/wastage/expire-now")
def run_expire_batches(
    payload: ActorBody = Body(default_factory=ActorBody),
    x_actor: str | None = Header(default=None, alias="X-Actor"),
):
    """Invoke CALL ExpireBatches() on demand, commit, and return newly expired batch count."""
    conn = get_mysql_conn()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """
            SELECT sb.batch_id, poi.product_id, p.name AS product_name,
                   sb.expiry_date, sb.quantity_remaining AS expired_qty
            FROM StockBatch sb
            JOIN PurchaseOrderItem poi ON poi.po_item_id = sb.po_item_id
            JOIN Product p ON p.product_id = poi.product_id
            WHERE sb.expiry_date < CURDATE() AND sb.quantity_remaining > 0
            ORDER BY sb.expiry_date ASC, sb.batch_id ASC
            """
        )
        to_expire = cur.fetchall()

        cur.execute("CALL ExpireBatches()")
        _consume_proc_results(cur)
        conn.commit()
    except mysql.connector.Error as err:
        conn.rollback()
        raise_mysql_http_error(err)
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()

    log_audit(
        actor=resolve_actor(payload.actor, x_actor),
        action="BATCH_EXPIRED",
        entity="StockBatch",
        entity_id="ExpireBatches",
        details={
            "newly_expired_batches": len(to_expire),
            "batches": to_expire,
        },
    )

    return to_jsonable(
        {
            "newly_expired_batches": len(to_expire),
            "batches": to_expire,
        }
    )


# ---------------------------------------------------------------------------
# 4. AI Forecasting & Replenishment
# ---------------------------------------------------------------------------

@app.get("/api/suggestions")
def list_suggestions():
    """List ReorderSuggestion rows joined with Product, Supplier, ABC class, and PO status."""
    with mysql_cursor() as (_conn, cur):
        cur.execute(
            """
            SELECT rs.suggestion_id, rs.product_id, p.name AS product_name,
                   p.category, p.unit, p.shelf_life_days, p.selling_price,
                   rs.supplier_id, sup.name AS supplier_name, sup.lead_time_days,
                   sp.agreed_price, sp.min_order_qty,
                   rs.suggested_qty, rs.forecast_cover_qty, rs.usable_stock,
                   on_order_qty(rs.product_id) AS on_order_qty,
                   COALESCE(pc.abc_class, 'C') AS abc_class,
                   COALESCE(pc.xyz_class, 'Z') AS xyz_class,
                   rs.status, rs.created_at, rs.decided_at, rs.po_id,
                   po.status AS po_status
            FROM ReorderSuggestion rs
            JOIN Product p ON p.product_id = rs.product_id
            JOIN Supplier sup ON sup.supplier_id = rs.supplier_id
            LEFT JOIN SupplierProduct sp
              ON sp.supplier_id = rs.supplier_id AND sp.product_id = rs.product_id
            LEFT JOIN ProductClassView pc ON pc.product_id = rs.product_id
            LEFT JOIN PurchaseOrder po ON po.po_id = rs.po_id
            ORDER BY FIELD(rs.status, 'PENDING', 'APPROVED', 'REJECTED'), rs.suggestion_id DESC
            """
        )
        rows = cur.fetchall()
    return to_jsonable(rows)


@app.post("/api/suggestions/generate")
def generate_suggestions(
    payload: GenerateSuggestionsRequest = Body(default_factory=GenerateSuggestionsRequest),
    x_actor: str | None = Header(default=None, alias="X-Actor"),
):
    """Invoke CALL GenerateReorderSuggestions(model, review_days), commit, and log to audit_log."""
    conn = get_mysql_conn()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            "CALL GenerateReorderSuggestions(%s, %s)",
            (payload.model, payload.review_days),
        )
        _consume_proc_results(cur)
        conn.commit()

        cur.execute("SELECT COUNT(*) AS cnt FROM ReorderSuggestion WHERE status = 'PENDING'")
        pending_count = int(cur.fetchone()["cnt"])
    except mysql.connector.Error as err:
        conn.rollback()
        raise_mysql_http_error(err)
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()

    log_audit(
        actor=resolve_actor(payload.actor, x_actor),
        action="REORDER_SUGGESTIONS_GENERATED",
        entity="ReorderSuggestion",
        entity_id=payload.model,
        details={
            "model": payload.model,
            "review_days": payload.review_days,
            "pending_count": pending_count,
        },
    )

    return {
        "model": payload.model,
        "review_days": payload.review_days,
        "pending_count": pending_count,
    }


@app.post("/api/suggestions/{suggestion_id}/approve")
def approve_suggestion(
    suggestion_id: int,
    payload: ActorBody = Body(default_factory=ActorBody),
    x_actor: str | None = Header(default=None, alias="X-Actor"),
):
    """Call ApproveSuggestion(suggestion_id) on a clean connection (manages its own transaction)."""
    # Verify existence on a separate quick read so ApproveSuggestion runs on a clean connection
    with mysql_cursor() as (_conn, cur):
        cur.execute(
            "SELECT suggestion_id FROM ReorderSuggestion WHERE suggestion_id = %s",
            (suggestion_id,),
        )
        if not cur.fetchone():
            raise HTTPException(status_code=404, detail=f"ReorderSuggestion {suggestion_id} not found")

    conn = get_mysql_conn()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("CALL ApproveSuggestion(%s)", (suggestion_id,))
        _consume_proc_results(cur)
        # ApproveSuggestion commits internally; read back the resulting row
        cur.execute(
            """
            SELECT suggestion_id, product_id, supplier_id, suggested_qty,
                   status, decided_at, po_id
            FROM ReorderSuggestion
            WHERE suggestion_id = %s
            """,
            (suggestion_id,),
        )
        updated = cur.fetchone()
    except mysql.connector.Error as err:
        try:
            conn.rollback()
        except Exception:
            pass
        raise_mysql_http_error(err)
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        cur.close()
        conn.close()

    log_audit(
        actor=resolve_actor(payload.actor, x_actor),
        action="SUGGESTION_APPROVED",
        entity="ReorderSuggestion",
        entity_id=suggestion_id,
        details={
            "po_id": updated["po_id"],
            "product_id": updated["product_id"],
            "supplier_id": updated["supplier_id"],
            "suggested_qty": updated["suggested_qty"],
        },
    )

    return to_jsonable(updated)


@app.post("/api/suggestions/{suggestion_id}/reject")
def reject_suggestion(
    suggestion_id: int,
    payload: ActorBody = Body(default_factory=ActorBody),
    x_actor: str | None = Header(default=None, alias="X-Actor"),
):
    """Reject a PENDING ReorderSuggestion."""
    conn = get_mysql_conn()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            "SELECT suggestion_id, status FROM ReorderSuggestion WHERE suggestion_id = %s FOR UPDATE",
            (suggestion_id,),
        )
        row = cur.fetchone()
        if not row:
            conn.rollback()
            raise HTTPException(status_code=404, detail=f"ReorderSuggestion {suggestion_id} not found")
        if row["status"] != "PENDING":
            conn.rollback()
            raise HTTPException(status_code=400, detail="Already decided")

        cur.execute(
            "UPDATE ReorderSuggestion SET status = 'REJECTED', decided_at = NOW() WHERE suggestion_id = %s",
            (suggestion_id,),
        )
        conn.commit()

        cur.execute(
            """
            SELECT suggestion_id, product_id, supplier_id, suggested_qty,
                   status, decided_at, po_id
            FROM ReorderSuggestion
            WHERE suggestion_id = %s
            """,
            (suggestion_id,),
        )
        updated = cur.fetchone()
    except mysql.connector.Error as err:
        conn.rollback()
        raise_mysql_http_error(err)
    except HTTPException:
        raise
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()

    log_audit(
        actor=resolve_actor(payload.actor, x_actor),
        action="SUGGESTION_REJECTED",
        entity="ReorderSuggestion",
        entity_id=suggestion_id,
        details={"product_id": updated["product_id"], "supplier_id": updated["supplier_id"]},
    )

    return to_jsonable(updated)


@app.post("/api/forecast/run")
def run_forecast_pipeline():
    """Execute ml/forecast_pipeline.py using the active Python interpreter and return summary."""
    script_path = ROOT_DIR / "ml" / "forecast_pipeline.py"
    proc = subprocess.run(
        [sys.executable, str(script_path)],
        cwd=str(ROOT_DIR),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise HTTPException(
            status_code=500,
            detail=f"Forecast pipeline failed (exit {proc.returncode}): {proc.stderr or proc.stdout}",
        )

    mongo_db = get_mongo_db()
    runs = list(
        mongo_db["forecast_runs"].find({}, {"_id": 0, "per_product": 0}).sort("timestamp", -1)
    )
    return to_jsonable(
        {
            "status": "completed",
            "stdout": proc.stdout,
            "runs": runs,
        }
    )


# ---------------------------------------------------------------------------
# 5. Analytics, Cross-Store Benchmarks & Audit
# ---------------------------------------------------------------------------

@app.get("/api/analytics/supplier-scorecard")
def analytics_supplier_scorecard():
    """Join MySQL SupplierScoreView + supplier wastage metrics with MongoDB market_prices."""
    with mysql_cursor() as (_conn, cur):
        cur.execute("SELECT CURDATE() AS curdate")
        curdate = cur.fetchone()["curdate"].isoformat()

        cur.execute(
            """
            SELECT sc.supplier_id, sup.name AS supplier_name, sup.status AS supplier_status,
                   sup.license_valid_until, sup.lead_time_days,
                   sc.product_id, p.name AS product_name, p.category, p.unit,
                   sc.pct_grade_a, sc.rejection_rate, sc.on_time_rate,
                   sc.effective_cost, sc.score
            FROM SupplierScoreView sc
            JOIN Supplier sup ON sup.supplier_id = sc.supplier_id
            JOIN Product p ON p.product_id = sc.product_id
            ORDER BY sc.product_id, sc.score DESC
            """
        )
        scorecard_rows = cur.fetchall()

        # Supplier Wastage Analysis: Wastage % per supplier
        cur.execute(
            """
            SELECT sup.supplier_id, sup.name AS supplier_name,
                   ROUND(SUM(w.quantity), 2) AS total_wasted_qty,
                   ROUND(SUM(sb.quantity_received), 2) AS total_received_qty,
                   ROUND(100 * SUM(w.quantity) / NULLIF(SUM(sb.quantity_received), 0), 1) AS wastage_pct
            FROM WastageLog w
            JOIN StockBatch sb ON sb.batch_id = w.batch_id
            JOIN PurchaseOrderItem poi ON poi.po_item_id = sb.po_item_id
            JOIN PurchaseOrder po ON po.po_id = poi.po_id
            JOIN Supplier sup ON sup.supplier_id = po.supplier_id
            GROUP BY sup.supplier_id, sup.name
            HAVING SUM(w.quantity) > 0
            ORDER BY wastage_pct DESC
            """
        )
        wastage_rows = cur.fetchall()

    # Cross-store join with MongoDB market_prices
    mongo_db = get_mongo_db()
    mp_agg = list(
        mongo_db["market_prices"].aggregate(
            [
                {"$match": {"date": {"$lte": curdate}}},
                {"$sort": {"date": -1}},
                {
                    "$group": {
                        "_id": "$product_id",
                        "latest_modal_price": {"$first": "$modal_price"},
                        "latest_date": {"$first": "$date"},
                        "avg_modal_price": {"$avg": "$modal_price"},
                        "market": {"$first": "$market"},
                    }
                },
            ]
        )
    )
    mandi_by_prod = {int(doc["_id"]): doc for doc in mp_agg}
    wastage_by_sup = {int(w["supplier_id"]): float(w["wastage_pct"]) for w in wastage_rows}

    for row in scorecard_rows:
        pid = int(row["product_id"])
        mp = mandi_by_prod.get(pid)
        eff_cost = float(row["effective_cost"]) if row["effective_cost"] is not None else None
        if mp and mp.get("latest_modal_price"):
            latest_modal = round(float(mp["latest_modal_price"]), 2)
            avg_modal = round(float(mp["avg_modal_price"]), 2)
            row["mandi_modal_price"] = latest_modal
            row["mandi_avg_modal_price"] = avg_modal
            row["mandi_date"] = mp["latest_date"]
            row["mandi_market"] = mp.get("market")
            row["pct_vs_mandi"] = (
                round(100.0 * (eff_cost - latest_modal) / latest_modal, 2)
                if eff_cost is not None
                else None
            )
            row["pct_vs_mandi_avg"] = (
                round(100.0 * (eff_cost - avg_modal) / avg_modal, 2)
                if eff_cost is not None and avg_modal > 0
                else None
            )
        else:
            row["mandi_modal_price"] = None
            row["mandi_avg_modal_price"] = None
            row["mandi_date"] = None
            row["mandi_market"] = None
            row["pct_vs_mandi"] = None
            row["pct_vs_mandi_avg"] = None
        row["supplier_wastage_pct"] = wastage_by_sup.get(int(row["supplier_id"]), 0.0)

    return to_jsonable(
        {
            "scorecard": scorecard_rows,
            "supplier_wastage": wastage_rows,
        }
    )


@app.get("/api/analytics/abc-xyz")
def analytics_abc_xyz():
    """Return full ProductClassView and demand variability wastage % of revenue by XYZ class."""
    with mysql_cursor() as (_conn, cur):
        cur.execute(
            """
            SELECT pc.product_id, p.name AS product_name, p.category, p.unit,
                   p.shelf_life_days, p.selling_price,
                   pc.revenue, pc.abc_class, pc.cv, pc.xyz_class
            FROM ProductClassView pc
            JOIN Product p ON p.product_id = pc.product_id
            ORDER BY pc.revenue DESC
            """
        )
        products = cur.fetchall()

        # Demand Variability Analysis: Wastage cost as % of revenue by XYZ class
        cur.execute(
            """
            SELECT pc.xyz_class,
                   COUNT(*) AS products,
                   ROUND(SUM(pp.waste_cost), 2) AS total_waste_cost,
                   ROUND(SUM(pp.revenue), 2) AS total_revenue,
                   ROUND(100 * SUM(pp.waste_cost) / NULLIF(SUM(pp.revenue), 0), 1) AS waste_pct_of_revenue
            FROM ProductClassView pc
            JOIN ProductProfitView pp ON pp.product_id = pc.product_id
            GROUP BY pc.xyz_class
            ORDER BY pc.xyz_class
            """
        )
        xyz_wastage = cur.fetchall()

    return to_jsonable(
        {
            "products": products,
            "wastage_by_xyz": xyz_wastage,
        }
    )


@app.get("/api/analytics/profitability")
def analytics_profitability():
    """Return full ProductProfitView and Class A margin leakage products below average net margin."""
    with mysql_cursor() as (_conn, cur):
        cur.execute(
            """
            SELECT pp.product_id, pp.product_name, pp.category,
                   COALESCE(pc.abc_class, 'C') AS abc_class,
                   COALESCE(pc.xyz_class, 'Z') AS xyz_class,
                   pp.revenue, pp.cogs, pp.waste_cost, pp.reject_cost,
                   pp.net_profit, pp.net_margin_pct
            FROM ProductProfitView pp
            LEFT JOIN ProductClassView pc ON pc.product_id = pp.product_id
            ORDER BY pp.net_profit DESC
            """
        )
        products = cur.fetchall()

        cur.execute(
            """
            SELECT ROUND(SUM(revenue), 2) AS total_revenue,
                   ROUND(SUM(cogs), 2) AS total_cogs,
                   ROUND(SUM(waste_cost), 2) AS total_waste_cost,
                   ROUND(SUM(reject_cost), 2) AS total_reject_cost,
                   ROUND(SUM(net_profit), 2) AS total_net_profit,
                   ROUND(100 * SUM(net_profit) / NULLIF(SUM(revenue), 0), 1) AS store_avg_net_margin_pct
            FROM ProductProfitView
            """
        )
        store_summary = cur.fetchone()

        # Margin Leakage Analysis: Class A products whose net margin is below the store average
        cur.execute(
            """
            SELECT pp.product_id, pp.product_name, pp.category,
                   pp.revenue, pp.waste_cost, pp.reject_cost,
                   pp.net_profit, pp.net_margin_pct
            FROM ProductProfitView pp
            JOIN ProductClassView pc ON pc.product_id = pp.product_id
            WHERE pc.abc_class = 'A'
              AND pp.net_margin_pct < (
                SELECT 100 * SUM(net_profit) / NULLIF(SUM(revenue), 0)
                FROM ProductProfitView
              )
            ORDER BY pp.net_margin_pct
            """
        )
        below_avg = cur.fetchall()

    return to_jsonable(
        {
            "products": products,
            "store_summary": store_summary,
            "class_a_below_avg_margin": below_avg,
        }
    )


@app.get("/api/analytics/forecast-accuracy")
def analytics_forecast_accuracy():
    """Return ForecastAccuracyView, baseline comparison audit (gbm >= seasonal_naive), and MongoDB forecast_runs."""
    with mysql_cursor() as (_conn, cur):
        cur.execute(
            """
            SELECT fa.product_id, p.name AS product_name, p.category, p.unit,
                   fa.model_name, fa.mae, fa.wape
            FROM ForecastAccuracyView fa
            JOIN Product p ON p.product_id = fa.product_id
            ORDER BY fa.product_id, fa.model_name
            """
        )
        accuracy_rows = cur.fetchall()

        # Baseline Comparison Audit: Products where gbm does NOT beat seasonal_naive
        cur.execute(
            """
            SELECT g.product_id, p.name AS product_name, p.category,
                   g.mae AS gbm_mae, n.mae AS seasonal_naive_mae,
                   g.wape AS gbm_wape, n.wape AS seasonal_naive_wape
            FROM ForecastAccuracyView g
            JOIN ForecastAccuracyView n
              ON n.product_id = g.product_id AND n.model_name = 'seasonal_naive'
            JOIN Product p ON p.product_id = g.product_id
            WHERE g.model_name = 'gbm' AND g.mae >= n.mae
            ORDER BY g.product_id
            """
        )
        not_beating = cur.fetchall()

    mongo_db = get_mongo_db()
    forecast_runs = list(
        mongo_db["forecast_runs"].find({}, {"_id": 0}).sort("timestamp", -1)
    )

    return to_jsonable(
        {
            "accuracy": accuracy_rows,
            "gbm_not_beating_naive": not_beating,
            "forecast_runs": forecast_runs,
        }
    )


@app.get("/api/analytics/forecast-series/{product_id}")
def analytics_forecast_series(product_id: int):
    """Return daily actuals + gbm & seasonal_naive predictions (last 28d + next 14d) for Chart.js."""
    with mysql_cursor() as (_conn, cur):
        cur.execute(
            "SELECT product_id, name, category, unit, selling_price FROM Product WHERE product_id = %s",
            (product_id,),
        )
        product = cur.fetchone()
        if not product:
            raise HTTPException(status_code=404, detail=f"Product {product_id} not found")

        cur.execute("SELECT CURDATE() AS curdate")
        curdate: datetime.date = cur.fetchone()["curdate"]
        start_date = curdate - datetime.timedelta(days=28)
        end_date = curdate + datetime.timedelta(days=13)

        cur.execute(
            """
            SELECT sale_date, qty_sold
            FROM DailyProductSalesView
            WHERE product_id = %s AND sale_date BETWEEN %s AND %s
            ORDER BY sale_date
            """,
            (product_id, start_date, curdate - datetime.timedelta(days=1)),
        )
        actuals_map = {r["sale_date"]: float(r["qty_sold"]) for r in cur.fetchall()}

        preds_by_model: dict[str, dict[datetime.date, float]] = {
            "gbm": {},
            "seasonal_naive": {},
        }
        for model in ("gbm", "seasonal_naive"):
            cur.execute(
                """
                SELECT run_ref
                FROM DemandForecast
                WHERE product_id = %s AND model_name = %s
                ORDER BY generated_at DESC
                LIMIT 1
                """,
                (product_id, model),
            )
            run_row = cur.fetchone()
            if run_row:
                cur.execute(
                    """
                    SELECT target_date, predicted_qty
                    FROM DemandForecast
                    WHERE product_id = %s AND model_name = %s AND run_ref = %s
                      AND target_date BETWEEN %s AND %s
                    ORDER BY target_date
                    """,
                    (product_id, model, run_row["run_ref"], start_date, end_date),
                )
                preds_by_model[model] = {
                    r["target_date"]: float(r["predicted_qty"]) for r in cur.fetchall()
                }

    total_days = (end_date - start_date).days + 1
    dates: list[str] = []
    actual_qty: list[float | None] = []
    gbm_qty: list[float | None] = []
    seasonal_naive_qty: list[float | None] = []
    records: list[dict[str, Any]] = []

    for i in range(total_days):
        d = start_date + datetime.timedelta(days=i)
        d_iso = d.isoformat()
        act = actuals_map.get(d, 0.0) if d < curdate else None
        gbm_v = preds_by_model["gbm"].get(d)
        sn_v = preds_by_model["seasonal_naive"].get(d)
        dates.append(d_iso)
        actual_qty.append(act)
        gbm_qty.append(gbm_v)
        seasonal_naive_qty.append(sn_v)
        records.append(
            {
                "date": d_iso,
                "is_future": d >= curdate,
                "actual_qty": act,
                "gbm_qty": gbm_v,
                "seasonal_naive_qty": sn_v,
            }
        )

    return to_jsonable(
        {
            "product": product,
            "curdate": curdate.isoformat(),
            "window": {"start": start_date.isoformat(), "end": end_date.isoformat()},
            "dates": dates,
            "actual_qty": actual_qty,
            "gbm_qty": gbm_qty,
            "seasonal_naive_qty": seasonal_naive_qty,
            "records": records,
        }
    )


@app.get("/api/analytics/markdown-candidates")
def analytics_markdown_candidates():
    """Near-Expiry Clearance Alerts: batches expiring within 2 days with stock > GBM forecast until expiry."""
    with mysql_cursor() as (_conn, cur):
        cur.execute(
            """
            SELECT sv.batch_id, sv.product_id, sv.product_name,
                   p.category, p.unit, p.selling_price,
                   sv.supplier_id, sup.name AS supplier_name,
                   sv.received_on, sv.expiry_date, sv.days_to_expiry,
                   sv.quantity_remaining, sv.quality_grade,
                   COALESCE((
                     SELECT SUM(f.predicted_qty)
                     FROM DemandForecast f
                     WHERE f.product_id = sv.product_id
                       AND f.model_name = 'gbm'
                       AND f.target_date BETWEEN CURDATE() AND sv.expiry_date
                   ), 0) AS forecast_demand_until_expiry
            FROM StockView sv
            JOIN Product p ON p.product_id = sv.product_id
            JOIN Supplier sup ON sup.supplier_id = sv.supplier_id
            WHERE sv.days_to_expiry BETWEEN 0 AND 2
              AND sv.quantity_remaining > (
                SELECT COALESCE(SUM(f.predicted_qty), 0)
                FROM DemandForecast f
                WHERE f.product_id = sv.product_id
                  AND f.model_name = 'gbm'
                  AND f.target_date BETWEEN CURDATE() AND sv.expiry_date
              )
            ORDER BY sv.days_to_expiry ASC, sv.quantity_remaining DESC
            """
        )
        rows = cur.fetchall()

    for r in rows:
        r["excess_qty"] = round(
            float(r["quantity_remaining"]) - float(r["forecast_demand_until_expiry"]), 2
        )
    return to_jsonable(rows)


@app.get("/api/analytics/backtest")
def analytics_backtest():
    """Serve docs/backtest_results.json."""
    backtest_path = ROOT_DIR / "docs" / "backtest_results.json"
    if not backtest_path.exists():
        raise HTTPException(status_code=404, detail="docs/backtest_results.json not found")
    with backtest_path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


@app.get("/api/audit-log")
def get_audit_log(limit: int = 20):
    """Return the latest entries from MongoDB audit_log."""
    mongo_db = get_mongo_db()
    docs = list(
        mongo_db["audit_log"]
        .find({}, {"_id": 0})
        .sort("timestamp", -1)
        .limit(min(max(limit, 1), 200))
    )
    return to_jsonable(docs, exclude_mongo_id=True)
