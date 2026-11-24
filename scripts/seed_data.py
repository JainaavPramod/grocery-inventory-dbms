"""
scripts/seed_data.py
Phase 2 — Chronological Data Simulator & MongoDB Population.

Resets `grocery_db` via db/schema.sql, clears the 3 `grocery_nosql` collections,
seeds master data (20 Indian grocery products, 6 suppliers, SupplierProduct),
populates 210 days of MongoDB `market_prices`, runs a 180-day chronological store
simulation (POs, graded receipts, FEFO sales via SellProduct, expiry/wastage,
MongoDB audit_log), restores true StockBatch expiry dates, and prints a full
verification report.
"""

from __future__ import annotations

import datetime
import math
import os
import random
import ssl
import subprocess
import sys
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

# Python 3.15 + mysql-connector-python compatibility shim (mirrors tests/conftest.py)
for _attr in ("PROTOCOL_TLSv1", "PROTOCOL_TLSv1_1", "PROTOCOL_TLSv1_2"):
    if not hasattr(ssl, _attr):
        setattr(ssl, _attr, getattr(ssl, "PROTOCOL_TLS", None))

import mysql.connector
import numpy as np
from dotenv import load_dotenv
from faker import Faker
from pymongo import MongoClient

# ---------------------------------------------------------------------------
# Configuration & Fixed Random Seed
# ---------------------------------------------------------------------------

SEED = 42
ROOT_DIR = Path(__file__).resolve().parent.parent
SCHEMA_PATH = ROOT_DIR / "db" / "schema.sql"
ENV_PATH = ROOT_DIR / ".env"

load_dotenv(ENV_PATH)

MYSQL_HOST = os.getenv("MYSQL_HOST", "localhost")
MYSQL_USER = os.getenv("MYSQL_USER", "root")
MYSQL_PASSWORD = os.getenv("MYSQL_PASSWORD", "")
MYSQL_DB = os.getenv("MYSQL_DB", "grocery_db")
MONGO_URI = os.getenv("MONGO_URI", "mongodb://localhost:27017")
MONGO_DB = os.getenv("MONGO_DB", "grocery_nosql")

SIM_DAYS = 180
MARKET_PAST_DAYS = 195
MARKET_FUTURE_DAYS = 15  # 195 + 15 = 210 days total


# ---------------------------------------------------------------------------
# Master Catalog Definitions (20 Products, 6 Suppliers)
# ---------------------------------------------------------------------------

# Format:
# (name, category, unit, shelf_life_days, selling_price, base_cost,
#  base_daily_qty, weekend_mult, active_prob, abc_hint, xyz_hint, high_waste)
PRODUCTS = [
    # --- Class A (Top ~80% revenue) ---
    ("Fresh Paneer",     "Other Edible", "kg",     7, 380.00, 285.00, 13.5, 1.55, 1.00, "A", "Y", True),
    ("Alphonso Mango",   "Fruit",        "kg",     5, 220.00, 160.00, 18.0, 1.50, 1.00, "A", "Y", True),
    ("Pomegranate",      "Fruit",        "kg",    10, 180.00, 122.00, 16.5, 1.35, 1.00, "A", "Y", False),
    ("Tomato",           "Vegetable",    "kg",     6,  45.00,  28.00, 54.0, 1.25, 1.00, "A", "X", False),
    ("Fresh Curd",       "Other Edible", "litre",  8,  70.00,  46.00, 32.0, 1.25, 1.00, "A", "X", False),

    # --- Class B (Next ~15% revenue) ---
    ("Onion",            "Vegetable",    "kg",    10,  40.00,  26.00, 21.0, 1.22, 1.00, "B", "X", False),
    ("Shimla Apple",     "Fruit",        "kg",    10, 185.00, 128.00,  3.8, 1.45, 0.96, "B", "Y", False),
    ("Robusta Banana",   "Fruit",        "kg",     5,  55.00,  36.00, 11.5, 1.25, 1.00, "B", "X", False),
    ("Potato",           "Vegetable",    "kg",    10,  38.00,  24.00, 13.5, 1.20, 1.00, "B", "X", False),
    ("Coriander",        "Leafy Green",  "bunch",  2,  20.00,  11.00, 18.0, 1.30, 1.00, "B", "X", False),
    ("Capsicum",         "Vegetable",    "kg",     7,  80.00,  52.00,  3.5, 1.45, 0.92, "B", "Y", False),

    # --- Class C (Last ~5% revenue; includes intermittent slow movers) ---
    ("Okra (Bhindi)",    "Vegetable",    "kg",     5,  60.00,  40.00,  4.2, 1.40, 0.42, "C", "Z", False),
    ("Spinach",          "Leafy Green",  "bunch",  3,  25.00,  14.00,  5.5, 1.45, 0.88, "C", "Y", False),
    ("Button Mushrooms", "Other Edible", "kg",     7, 240.00, 168.00,  1.4, 1.60, 0.35, "C", "Z", False),
    ("Carrot",           "Vegetable",    "kg",     8,  55.00,  36.00,  2.6, 1.40, 0.85, "C", "Y", False),
    ("Papaya",           "Fruit",        "kg",     6,  50.00,  33.00,  2.4, 1.35, 0.80, "C", "Y", False),
    ("Moong Sprouts",    "Other Edible", "kg",     7, 120.00,  80.00,  2.0, 1.30, 0.32, "C", "Z", False),
    ("Tender Coconut",   "Other Edible", "piece", 12,  55.00,  35.00,  4.0, 1.45, 0.38, "C", "Z", False),
    ("Mint Leaves",      "Leafy Green",  "bunch",  2,  15.00,   8.50,  6.0, 1.35, 0.40, "C", "Z", False),
    ("Curry Leaves",     "Leafy Green",  "bunch",  3,  12.00,   6.50,  6.5, 1.25, 0.36, "C", "Z", False),
]

# Suppliers:
# 5 ACTIVE with valid licenses (1 expiring within 15 days), 1 already EXPIRED.
SUPPLIERS = [
    {
        "key": "kaveri",
        "name": "Kaveri Fresh Farms",
        "location": "Kanakapura Road, Bengaluru",
        "license_no": "FSSAI-KA-2026-1041",
        "license_offset_days": 300,
        "lead_time_days": 1,
        "status": "ACTIVE",
        "grade_probs": (0.86, 0.12, 0.02),
        "on_time_prob": 0.94,
        "reject_range": (0.00, 0.03),
        "price_mult": 1.04,
    },
    {
        "key": "nandi",
        "name": "Nandi Valley Agro",
        "location": "Chikkaballapur, Karnataka",
        "license_no": "FSSAI-KA-2026-2088",
        "license_offset_days": 220,
        "lead_time_days": 2,
        "status": "ACTIVE",
        "grade_probs": (0.64, 0.28, 0.08),
        "on_time_prob": 0.84,
        "reject_range": (0.02, 0.06),
        "price_mult": 0.98,
    },
    {
        "key": "deccan",
        "name": "Deccan Greens & Organics",
        "location": "Hoskote, Bengaluru Rural",
        "license_no": "FSSAI-KA-2025-3319",
        "license_offset_days": 11,   # Expiring within 15 days (Sample Query 5)
        "lead_time_days": 1,
        "status": "ACTIVE",
        "grade_probs": (0.48, 0.37, 0.15),
        "on_time_prob": 0.72,
        "reject_range": (0.04, 0.11),
        "price_mult": 0.93,
    },
    {
        "key": "sahyadri",
        "name": "Sahyadri Dairy & Cold Chain",
        "location": "Peenya Industrial Area, Bengaluru",
        "license_no": "FSSAI-KA-2026-4412",
        "license_offset_days": 365,
        "lead_time_days": 1,
        "status": "ACTIVE",
        "grade_probs": (0.80, 0.16, 0.04),
        "on_time_prob": 0.91,
        "reject_range": (0.01, 0.04),
        "price_mult": 1.01,
    },
    {
        "key": "krmarket",
        "name": "KR Market Wholesale Traders",
        "location": "KR Market, Bengaluru",
        "license_no": "FSSAI-KA-2026-5590",
        "license_offset_days": 150,
        "lead_time_days": 2,
        "status": "ACTIVE",
        "grade_probs": (0.35, 0.43, 0.22),
        "on_time_prob": 0.64,
        "reject_range": (0.07, 0.16),
        "price_mult": 0.90,
    },
    {
        "key": "lakshmi_exp",
        "name": "Sri Lakshmi Agro Exports",
        "location": "Yeshwanthpur APMC, Bengaluru",
        "license_no": "FSSAI-KA-2024-9901",
        "license_offset_days": -18,  # Already expired (trg_po_license_check demo)
        "lead_time_days": 3,
        "status": "ACTIVE",
        "grade_probs": (0.50, 0.35, 0.15),
        "on_time_prob": 0.70,
        "reject_range": (0.05, 0.12),
        "price_mult": 0.88,
    },
]

# Which suppliers offer each product (first in active list is primary preferred source,
# others serve as secondary/comparison sources). Expired supplier gets a few items
# in SupplierProduct too, though NO POs are placed to it.
PRODUCT_SUPPLIER_MAP = {
    "Fresh Paneer":     ["sahyadri", "krmarket", "deccan"],
    "Alphonso Mango":   ["nandi", "krmarket", "kaveri"],
    "Pomegranate":      ["kaveri", "nandi", "krmarket"],
    "Tomato":           ["kaveri", "nandi", "krmarket", "lakshmi_exp"],
    "Fresh Curd":       ["sahyadri", "deccan"],
    "Onion":            ["nandi", "krmarket", "lakshmi_exp"],
    "Shimla Apple":     ["sahyadri", "nandi", "krmarket"],
    "Robusta Banana":   ["kaveri", "nandi", "krmarket"],
    "Potato":           ["nandi", "krmarket", "lakshmi_exp"],
    "Coriander":        ["kaveri", "deccan", "krmarket", "lakshmi_exp"],
    "Capsicum":         ["kaveri", "nandi"],
    "Okra (Bhindi)":    ["kaveri", "deccan", "krmarket"],
    "Spinach":          ["kaveri", "deccan"],
    "Button Mushrooms": ["sahyadri", "deccan"],
    "Carrot":           ["nandi", "kaveri"],
    "Papaya":           ["nandi", "deccan", "krmarket"],
    "Moong Sprouts":    ["sahyadri", "deccan"],
    "Tender Coconut":   ["kaveri", "krmarket"],
    "Mint Leaves":      ["deccan", "kaveri"],
    "Curry Leaves":     ["deccan", "kaveri", "krmarket"],
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def reset_mysql_schema() -> None:
    """Execute db/schema.sql via mysql CLI to reset grocery_db cleanly."""
    cmd = ["mysql", f"-h{MYSQL_HOST}", f"-u{MYSQL_USER}"]
    if MYSQL_PASSWORD:
        cmd.append(f"-p{MYSQL_PASSWORD}")
    with open(SCHEMA_PATH, "rb") as f:
        res = subprocess.run(cmd, stdin=f, capture_output=True)
    if res.returncode != 0:
        raise RuntimeError(
            f"mysql schema load failed ({res.returncode}): "
            f"{res.stderr.decode(errors='replace')}"
        )


def get_mysql_conn():
    conn = mysql.connector.connect(
        host=MYSQL_HOST,
        user=MYSQL_USER,
        password=MYSQL_PASSWORD,
        database=MYSQL_DB,
    )
    conn.autocommit = False
    return conn


def get_mongo_db():
    client = MongoClient(MONGO_URI)
    return client, client[MONGO_DB]


def round_qty(val: float, unit: str) -> float:
    """Round quantities appropriately by unit (integers for piece/bunch, 0.5 for kg/litre)."""
    if unit in ("piece", "bunch"):
        return float(max(1, int(round(val))))
    return round(max(0.5, round(val * 2.0) / 2.0), 2)


def round2(val: float) -> float:
    return float(round(val, 2))


def compute_moq(unit: str, base_daily_qty: float) -> float:
    if unit in ("piece", "bunch"):
        return float(max(5, int(round(base_daily_qty * 0.6))))
    if base_daily_qty >= 20:
        return 10.0
    if base_daily_qty >= 8:
        return 5.0
    return 2.0


def is_festival_multiplier(sim_date: datetime.date, today: datetime.date) -> float:
    """Return a demand multiplier for synthetic Indian festival spikes over past 180 days."""
    # Place 4 realistic festival spikes relative to `today` so they always sit inside
    # the 180-day simulation regardless of wall-clock run date (plus last-90-day coverage).
    days_ago = (today - sim_date).days
    festival_windows = [
        (145, 148, 1.75),  # Mid-summer festive spike
        (95, 98, 1.90),    # Rakhi / Janmashtami-style spike
        (46, 50, 2.05),    # Dussehra / Navratri peak
        (16, 20, 2.35),    # Diwali peak (inside last 90 days)
    ]
    for lo, hi, mult in festival_windows:
        if lo <= days_ago <= hi:
            return mult
    return 1.0


# ---------------------------------------------------------------------------
# Seeding Steps
# ---------------------------------------------------------------------------

def seed_master_data(cur, fake: Faker, today: datetime.date, rng: np.random.Generator):
    """Insert 6 suppliers, 20 products, and SupplierProduct mappings."""
    supplier_map = {}  # key -> dict with supplier_id and profile
    for idx, s in enumerate(SUPPLIERS):
        valid_until = today + datetime.timedelta(days=s["license_offset_days"])
        phone = f"98{rng.integers(10000000, 99999999)}"
        cur.execute(
            """
            INSERT INTO Supplier
              (name, phone, location, license_no, license_valid_until, lead_time_days, status)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (
                s["name"],
                phone,
                s["location"],
                s["license_no"],
                valid_until,
                s["lead_time_days"],
                s["status"],
            ),
        )
        sid = cur.lastrowid
        supplier_map[s["key"]] = {**s, "supplier_id": sid, "license_valid_until": valid_until}

    product_map = {}  # name -> dict
    products_by_id = {}
    for p in PRODUCTS:
        name, cat, unit, shelf, sell_p, base_cost, base_qty, wk_mult, act_prob, abc_h, xyz_h, high_w = p
        cur.execute(
            """
            INSERT INTO Product (category, name, unit, shelf_life_days, selling_price)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (cat, name, unit, shelf, sell_p),
        )
        pid = cur.lastrowid
        pdata = {
            "product_id": pid,
            "name": name,
            "category": cat,
            "unit": unit,
            "shelf_life_days": shelf,
            "selling_price": sell_p,
            "base_cost": base_cost,
            "base_daily_qty": base_qty,
            "weekend_mult": wk_mult,
            "active_prob": act_prob,
            "abc_hint": abc_h,
            "xyz_hint": xyz_h,
            "high_waste": high_w,
            "suppliers": [],
        }
        product_map[name] = pdata
        products_by_id[pid] = pdata

    for pname, skeys in PRODUCT_SUPPLIER_MAP.items():
        pdata = product_map[pname]
        pid = pdata["product_id"]
        moq = compute_moq(pdata["unit"], pdata["base_daily_qty"])
        for rank, skey in enumerate(skeys):
            sinfo = supplier_map[skey]
            jitter = float(rng.uniform(0.98, 1.02))
            agreed = round2(pdata["base_cost"] * sinfo["price_mult"] * jitter)
            cur.execute(
                """
                INSERT INTO SupplierProduct (supplier_id, product_id, agreed_price, min_order_qty)
                VALUES (%s, %s, %s, %s)
                """,
                (sinfo["supplier_id"], pid, agreed, moq),
            )
            if sinfo["license_offset_days"] >= 0:
                pdata["suppliers"].append({
                    "supplier_id": sinfo["supplier_id"],
                    "key": skey,
                    "name": sinfo["name"],
                    "agreed_price": agreed,
                    "moq": moq,
                    "lead_time_days": sinfo["lead_time_days"],
                    "rank": rank,
                    "profile": sinfo,
                })

    return supplier_map, product_map, products_by_id


def populate_market_prices(mongo_db, products_by_id: dict, today: datetime.date, rng: np.random.Generator) -> int:
    """Populate 210 days (-194 to +15 inclusive) of wholesale mandi prices for all 20 products."""
    docs = []
    start_offset = -(MARKET_PAST_DAYS - 1)  # -194 .. +15 -> 210 days
    end_offset = MARKET_FUTURE_DAYS
    days = list(range(start_offset, end_offset + 1))

    for pid, pdata in products_by_id.items():
        base_modal = pdata["base_cost"] * 0.94  # wholesale APMC modal slightly below delivered agreed cost
        # Smooth AR(1) + seasonal wave per product
        drift = 0.0
        phase = float(rng.uniform(0, 2 * math.pi))
        for i, offset in enumerate(days):
            d = today + datetime.timedelta(days=offset)
            seasonal = 0.07 * math.sin(2 * math.pi * i / 45.0 + phase)
            drift = 0.85 * drift + float(rng.normal(0.0, 0.02))
            modal = max(3.0, base_modal * (1.0 + seasonal + drift))
            spread_low = float(rng.uniform(0.08, 0.16))
            spread_high = float(rng.uniform(0.08, 0.18))
            min_p = round2(max(2.0, modal * (1.0 - spread_low)))
            max_p = round2(modal * (1.0 + spread_high))
            modal_p = round2(modal)
            docs.append({
                "product_id": pid,
                "commodity": pdata["name"],
                "market": "Bengaluru APMC",
                "date": d.isoformat(),
                "min_price": min_p,
                "max_price": max_p,
                "modal_price": modal_p,
                "unit": pdata["unit"],
            })

    mongo_db["market_prices"].insert_many(docs)
    return len(docs)


def choose_supplier_for_order(pdata: dict, rng: np.random.Generator) -> dict:
    """Pick an active supplier for a product, favoring primary source so Sample Query 1 has a clear winner."""
    sups = pdata["suppliers"]
    if len(sups) == 1:
        return sups[0]
    if pdata["high_waste"]:
        # For high-waste Class A products, mix in cheaper/higher-rejection secondary supplier ~45% of the time
        weights = [0.52, 0.33, 0.15][:len(sups)]
    elif pdata["name"] == "Coriander":
        # Ensure Kaveri Fresh Farms dominates Coriander sales while Deccan & KR Market still get volume
        weights = [0.62, 0.24, 0.14][:len(sups)]
    else:
        weights = [0.65, 0.25, 0.10][:len(sups)]
    weights = np.array(weights, dtype=float)
    weights /= weights.sum()
    idx = int(rng.choice(len(sups), p=weights))
    return sups[idx]


def run_simulation(
    conn,
    cur,
    mongo_db,
    products_by_id: dict,
    today: datetime.date,
    rng: np.random.Generator,
    py_rng: random.Random,
):
    """Simulate 180 chronological days up to `today`, keeping all triggers/procedures active."""
    sim_start = today - datetime.timedelta(days=SIM_DAYS - 1)
    run_now = datetime.datetime.now()
    audit_buffer = []

    def clamp_today_ts(ts: datetime.datetime) -> datetime.datetime:
        """Ensure simulated timestamps on `today` never exceed current wall-clock time."""
        if ts >= run_now:
            # Spread clamped timestamps cleanly in the last few minutes before `run_now`
            sec_offset = 60 + (ts.hour * 60 + ts.minute) % 600
            return (run_now - datetime.timedelta(seconds=sec_offset)).replace(microsecond=0)
        return ts

    # In-memory mirrors of open POs and active batches (for fast scheduling)
    # active_batches[pid] = list of dicts {batch_id, actual_expiry, remaining}
    active_batches = defaultdict(list)
    # scheduled_deliveries[delivery_date] = list of dicts
    scheduled_deliveries = defaultdict(list)
    # on_order[pid] = float
    on_order = defaultdict(float)

    actors_staff = ["staff_ravi", "staff_anita", "staff_kiran"]
    actors_mgr = ["manager_priya", "owner_suresh"]
    payment_modes = ["UPI", "CASH", "CARD"]
    payment_probs = [0.58, 0.24, 0.18]

    def flush_audit_if_needed(force=False):
        if len(audit_buffer) >= 2500 or (force and audit_buffer):
            mongo_db["audit_log"].insert_many(audit_buffer)
            audit_buffer.clear()

    def usable_qty(pid: int) -> float:
        return round(sum(b["remaining"] for b in active_batches[pid] if b["remaining"] > 0), 2)

    def place_po(pid: int, sup: dict, qty_ordered: float, order_date: datetime.date, delivery_offset_override: int | None = None):
        lead = sup["lead_time_days"]
        expected_date = order_date + datetime.timedelta(days=lead)
        cur.execute(
            """
            INSERT INTO PurchaseOrder (supplier_id, order_date, expected_date, status)
            VALUES (%s, %s, %s, 'SENT')
            """,
            (sup["supplier_id"], order_date, expected_date),
        )
        po_id = cur.lastrowid
        cur.execute(
            """
            INSERT INTO PurchaseOrderItem (po_id, product_id, quantity_ordered, unit_price)
            VALUES (%s, %s, %s, %s)
            """,
            (po_id, pid, qty_ordered, sup["agreed_price"]),
        )
        po_item_id = cur.lastrowid

        # Determine actual arrival date based on supplier on_time_prob
        if delivery_offset_override is not None:
            actual_arrival = order_date + datetime.timedelta(days=delivery_offset_override)
        else:
            if rng.random() <= sup["profile"]["on_time_prob"]:
                delay = 0
            else:
                delay = int(rng.choice([1, 2], p=[0.7, 0.3]))
            actual_arrival = expected_date + datetime.timedelta(days=delay)

        on_order[pid] += qty_ordered
        scheduled_deliveries[actual_arrival].append({
            "po_id": po_id,
            "po_item_id": po_item_id,
            "product_id": pid,
            "sup": sup,
            "qty_ordered": qty_ordered,
            "expected_date": expected_date,
        })
        po_ts = clamp_today_ts(
            datetime.datetime.combine(order_date, datetime.time(9, int(rng.integers(0, 55))))
        )
        audit_buffer.append({
            "actor": py_rng.choice(actors_mgr),
            "action": "PO_CREATED",
            "entity": "PurchaseOrder",
            "entity_id": po_id,
            "timestamp": po_ts.isoformat(),
            "details": {
                "product_id": pid,
                "supplier_id": sup["supplier_id"],
                "quantity_ordered": qty_ordered,
                "expected_date": expected_date.isoformat(),
            },
        })

    # Pre-seed initial stock arriving on sim_start (ordered 1-2 days prior)
    for pid, pdata in products_by_id.items():
        sup = pdata["suppliers"][0]
        lead = sup["lead_time_days"]
        init_order_date = sim_start - datetime.timedelta(days=lead)
        init_qty = round_qty(
            max(sup["moq"], pdata["base_daily_qty"] * min(3, pdata["shelf_life_days"] - 1)),
            pdata["unit"],
        )
        place_po(pid, sup, init_qty, init_order_date, delivery_offset_override=lead)

    conn.commit()

    # Main 180-day chronological loop
    for day_idx in range(SIM_DAYS):
        sim_date = sim_start + datetime.timedelta(days=day_idx)
        days_to_today = (today - sim_date).days  # 179 down to 0
        dow = sim_date.weekday()  # 0=Mon .. 6=Sun
        is_weekend = dow >= 5
        is_friday = dow == 4
        fest_mult = is_festival_multiplier(sim_date, today)

        # ------------------------------------------------------------------
        # 1. Start of day: Expire batches whose actual_expiry < sim_date
        # ------------------------------------------------------------------
        for pid, batches in active_batches.items():
            still_active = []
            for b in batches:
                if b["remaining"] <= 0:
                    continue
                if b["actual_expiry"] < sim_date:
                    qty_exp = round(b["remaining"], 2)
                    exp_ts = clamp_today_ts(datetime.datetime.combine(sim_date, datetime.time(6, 0)))
                    cur.execute(
                        """
                        INSERT INTO WastageLog (batch_id, quantity, reason, logged_at)
                        VALUES (%s, %s, 'EXPIRED', %s)
                        """,
                        (b["batch_id"], qty_exp, exp_ts),
                    )
                    b["remaining"] = 0.0
                    audit_buffer.append({
                        "actor": "system_scheduler",
                        "action": "BATCH_EXPIRED",
                        "entity": "WastageLog",
                        "entity_id": cur.lastrowid,
                        "timestamp": exp_ts.isoformat(),
                        "details": {
                            "batch_id": b["batch_id"],
                            "product_id": pid,
                            "quantity": qty_exp,
                        },
                    })
                else:
                    still_active.append(b)
            active_batches[pid] = still_active

        # ------------------------------------------------------------------
        # 2. Receive deliveries scheduled for sim_date
        # ------------------------------------------------------------------
        for dlv in scheduled_deliveries.pop(sim_date, []):
            pid = dlv["product_id"]
            pdata = products_by_id[pid]
            sup = dlv["sup"]
            prof = sup["profile"]
            qty_ord = dlv["qty_ordered"]

            # Determine rejection & quality grade
            lo_rej, hi_rej = prof["reject_range"]
            rej_frac = float(rng.uniform(lo_rej, hi_rej))
            if pdata["high_waste"]:
                rej_frac = min(0.22, rej_frac + 0.05)

            if pdata["unit"] in ("piece", "bunch"):
                qty_rej = float(int(round(qty_ord * rej_frac)))
            else:
                qty_rej = round(round((qty_ord * rej_frac) * 2.0) / 2.0, 2)
            qty_rej = min(qty_rej, max(0.0, qty_ord - (1.0 if pdata["unit"] in ("piece", "bunch") else 0.5)))
            qty_acc = round(qty_ord - qty_rej, 2)

            grade = str(rng.choice(["A", "B", "C"], p=prof["grade_probs"]))
            unit_cost = round2(sup["agreed_price"] * float(rng.uniform(0.98, 1.02)))
            actual_expiry = sim_date + datetime.timedelta(days=pdata["shelf_life_days"])
            # Shift +365 days during simulation so SellProduct & trg_saleitem_guard allow historical sales
            shifted_expiry = actual_expiry + datetime.timedelta(days=365)

            cur.execute(
                """
                INSERT INTO StockBatch
                  (po_item_id, received_on, expiry_date, quantity_received,
                   quantity_rejected, unit_cost, quality_grade)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (dlv["po_item_id"], sim_date, shifted_expiry, qty_acc, qty_rej, unit_cost, grade),
            )
            batch_id = cur.lastrowid
            on_order[pid] = max(0.0, round(on_order[pid] - qty_ord, 2))
            active_batches[pid].append({
                "batch_id": batch_id,
                "actual_expiry": actual_expiry,
                "remaining": qty_acc,
            })
            # Maintain FEFO order in Python mirror
            active_batches[pid].sort(key=lambda x: (x["actual_expiry"], x["batch_id"]))

            recv_ts = clamp_today_ts(
                datetime.datetime.combine(sim_date, datetime.time(7, int(rng.integers(0, 55))))
            )
            audit_buffer.append({
                "actor": py_rng.choice(actors_staff),
                "action": "BATCH_RECEIVED",
                "entity": "StockBatch",
                "entity_id": batch_id,
                "timestamp": recv_ts.isoformat(),
                "details": {
                    "po_id": dlv["po_id"],
                    "product_id": pid,
                    "supplier_id": sup["supplier_id"],
                    "quantity_received": qty_acc,
                    "quantity_rejected": qty_rej,
                    "quality_grade": grade,
                },
            })

        # ------------------------------------------------------------------
        # 3. Occasional SPOILED / DAMAGED wastage on active stock
        # ------------------------------------------------------------------
        for pid, batches in active_batches.items():
            pdata = products_by_id[pid]
            spoil_prob = 0.08 if pdata["high_waste"] else 0.02
            for b in batches:
                if b["remaining"] >= 4.0 and rng.random() < spoil_prob:
                    frac = float(rng.uniform(0.04, 0.12 if pdata["high_waste"] else 0.07))
                    qty_w = round_qty(b["remaining"] * frac, pdata["unit"])
                    qty_w = min(qty_w, round(b["remaining"] - 1.0, 2))
                    if qty_w > 0:
                        reason = str(rng.choice(["SPOILED", "DAMAGED"], p=[0.65, 0.35]))
                        w_ts = clamp_today_ts(
                            datetime.datetime.combine(sim_date, datetime.time(13, int(rng.integers(0, 55))))
                        )
                        cur.execute(
                            """
                            INSERT INTO WastageLog (batch_id, quantity, reason, logged_at)
                            VALUES (%s, %s, %s, %s)
                            """,
                            (b["batch_id"], qty_w, reason, w_ts),
                        )
                        b["remaining"] = round(b["remaining"] - qty_w, 2)
                        audit_buffer.append({
                            "actor": py_rng.choice(actors_staff),
                            "action": "WASTAGE_LOGGED",
                            "entity": "WastageLog",
                            "entity_id": cur.lastrowid,
                            "timestamp": w_ts.isoformat(),
                            "details": {
                                "batch_id": b["batch_id"],
                                "product_id": pid,
                                "quantity": qty_w,
                                "reason": reason,
                            },
                        })

        # ------------------------------------------------------------------
        # 4. Simulate daily demand & customer bills (CALL SellProduct)
        # ------------------------------------------------------------------
        daily_product_sales = {}
        for pid, pdata in products_by_id.items():
            avail = usable_qty(pid)
            if avail <= 0:
                continue

            # For near-expiry markdown demo: keep excess stock on a few batches in the last 2 days
            # by gently throttling sales on 3 specific products on days -2..-1 if needed,
            # while still letting them sell some units.
            if rng.random() > pdata["active_prob"]:
                continue

            wk_factor = pdata["weekend_mult"] if is_weekend else (1.12 if is_friday else 1.0)
            noise = float(rng.normal(1.0, 0.14 if pdata["xyz_hint"] == "X" else 0.38))
            noise = max(0.25, min(1.95, noise))
            target = pdata["base_daily_qty"] * wk_factor * fest_mult * noise

            # For near-expiry markdown candidates on the last 2 days, preserve excess on older batch
            if days_to_today <= 2 and pdata["name"] in ("Alphonso Mango", "Robusta Banana", "Coriander", "Spinach"):
                target *= 0.45

            qty_to_sell = round_qty(target, pdata["unit"])
            qty_to_sell = min(qty_to_sell, avail)
            if qty_to_sell > 0:
                daily_product_sales[pid] = qty_to_sell

        # Split daily_product_sales into realistic multi-item customer bills
        # Each product's daily quantity is broken into 1..k small retail basket lines
        basket_lines = []
        for pid, total_q in daily_product_sales.items():
            pdata = products_by_id[pid]
            if pdata["unit"] in ("piece", "bunch"):
                n_lines = min(int(total_q), int(rng.integers(3, 10)) if total_q >= 6 else int(rng.integers(1, 4)))
                n_lines = max(1, n_lines)
                parts = rng.multinomial(int(total_q), np.ones(n_lines) / n_lines)
                for q_part in parts:
                    if q_part > 0:
                        basket_lines.append((pid, float(q_part), pdata["selling_price"]))
            else:
                n_lines = int(rng.integers(4, 14)) if total_q >= 12 else (int(rng.integers(2, 6)) if total_q >= 3 else 1)
                half_units = int(round(total_q * 2))
                n_lines = min(n_lines, max(1, half_units))
                parts = rng.multinomial(half_units, np.ones(n_lines) / n_lines)
                for hp in parts:
                    if hp > 0:
                        basket_lines.append((pid, round(hp / 2.0, 2), pdata["selling_price"]))

        py_rng.shuffle(basket_lines)

        # Group basket lines into Sale bills (avoiding duplicate product in one bill or allowing separate lines)
        idx_line = 0
        while idx_line < len(basket_lines):
            bill_size = int(rng.integers(2, 6))
            chunk = basket_lines[idx_line: idx_line + bill_size]
            idx_line += bill_size

            # Aggregate same product within a single bill so each bill line is clean
            merged = defaultdict(float)
            prices = {}
            for pid, q, pr in chunk:
                merged[pid] = round(merged[pid] + q, 2)
                prices[pid] = pr

            sale_hour = int(rng.integers(8, 22))
            sale_min = int(rng.integers(0, 60))
            sold_at = clamp_today_ts(datetime.datetime.combine(sim_date, datetime.time(sale_hour, sale_min)))
            pay_mode = str(rng.choice(payment_modes, p=payment_probs))

            cur.execute(
                "INSERT INTO Sale (sold_at, payment_mode) VALUES (%s, %s)",
                (sold_at, pay_mode),
            )
            sale_id = cur.lastrowid

            bill_total = 0.0
            for pid, q in merged.items():
                pr = prices[pid]
                cur.execute("CALL SellProduct(%s, %s, %s, %s)", (sale_id, pid, q, pr))
                # Deduct in Python FEFO mirror to stay 100% synchronized
                rem_need = q
                for b in active_batches[pid]:
                    if rem_need <= 0:
                        break
                    if b["remaining"] <= 0:
                        continue
                    take = min(rem_need, b["remaining"])
                    b["remaining"] = round(b["remaining"] - take, 2)
                    rem_need = round(rem_need - take, 2)
                bill_total += q * pr

            audit_buffer.append({
                "actor": py_rng.choice(actors_staff),
                "action": "SALE_COMPLETED",
                "entity": "Sale",
                "entity_id": sale_id,
                "timestamp": sold_at.isoformat(),
                "details": {
                    "payment_mode": pay_mode,
                    "items_count": len(merged),
                    "total_amount": round2(bill_total),
                },
            })

        # ------------------------------------------------------------------
        # 5. Replenishment check at end of day (place POs as needed)
        # ------------------------------------------------------------------
        for pid, pdata in products_by_id.items():
            sup = choose_supplier_for_order(pdata, rng)
            avail = usable_qty(pid)
            pending = on_order[pid]
            eff_stock = avail + pending

            # Estimate cover days within shelf life
            cover_days = min(sup["lead_time_days"] + 2, max(2, pdata["shelf_life_days"] - 1))
            expected_daily = pdata["base_daily_qty"] * pdata["active_prob"]
            reorder_point = expected_daily * (sup["lead_time_days"] + 1.0)

            # High-waste Class A items intentionally carry an aggressive buffer (more expiry/wastage)
            buffer_mult = 1.65 if pdata["high_waste"] else 1.15
            # Class Z slow movers get occasional over-order by MOQ so XYZ wastage correlation holds
            if pdata["xyz_hint"] == "Z":
                buffer_mult = 1.45

            # Special end-of-simulation engineering (days -5 to 0) for live demos:
            # 1) Guarantee batches expiring within 0-2 days with excess stock
            # 2) Guarantee 2+ active batches for several products (FEFO split demo)
            force_near_expiry_order = (
                days_to_today in (2, 3, 4)
                and pdata["name"] in ("Alphonso Mango", "Robusta Banana", "Spinach", "Coriander")
            )
            force_fresh_second_batch = (
                days_to_today in (1, 0)
                and sup["lead_time_days"] == 1
                and pdata["name"] in ("Coriander", "Tomato", "Fresh Paneer", "Alphonso Mango", "Robusta Banana", "Fresh Curd")
                and len([b for b in active_batches[pid] if b["remaining"] > 0]) < 2
            )

            if force_near_expiry_order and days_to_today <= pdata["shelf_life_days"]:
                # Place an order sized to arrive before today with excess qty so a batch expires in 0-2 days
                # with remaining stock > forecast demand until expiry (for Sample Query 4 markdown demo).
                target_delivery_days_ago = min(3, max(1, pdata["shelf_life_days"] - 1))
                if days_to_today == target_delivery_days_ago + 1:
                    fast_sup = min(pdata["suppliers"], key=lambda s: s["lead_time_days"])
                    qty_ord = round_qty(
                        max(fast_sup["moq"], pdata["base_daily_qty"] * (target_delivery_days_ago + 3.2)),
                        pdata["unit"],
                    )
                    place_po(pid, fast_sup, qty_ord, sim_date, delivery_offset_override=1)
                    continue

            if force_fresh_second_batch:
                # Arrive today if days_to_today == 1, or leave as open SENT PO if days_to_today == 0
                fast_sup = min(pdata["suppliers"], key=lambda s: s["lead_time_days"])
                qty_ord = round_qty(max(fast_sup["moq"], pdata["base_daily_qty"] * 2.0), pdata["unit"])
                if days_to_today == 1:
                    place_po(pid, fast_sup, qty_ord, sim_date, delivery_offset_override=1)
                    continue

            if eff_stock < reorder_point:
                target_qty = max(0.0, expected_daily * cover_days * buffer_mult - eff_stock)
                moq = sup["moq"]
                qty_ord = math.ceil(target_qty / moq) * moq
                qty_ord = max(moq, round_qty(qty_ord, pdata["unit"]))
                if qty_ord > 0:
                    # In the last 2 days, allow a few normal POs to stay open ('SENT') for on_order_qty()
                    place_po(pid, sup, qty_ord, sim_date)

        conn.commit()
        flush_audit_if_needed(force=False)

    # Restore true expiry dates (+365 day offset removed)
    cur.execute("UPDATE StockBatch SET expiry_date = DATE_SUB(expiry_date, INTERVAL 365 DAY)")
    conn.commit()
    flush_audit_if_needed(force=True)


# ---------------------------------------------------------------------------
# Verification Report
# ---------------------------------------------------------------------------

def print_verification_report(cur, mongo_db) -> None:
    print("\n" + "=" * 78)
    print("PHASE 2 SEEDING & SIMULATION VERIFICATION REPORT")
    print("=" * 78)

    # 1. Row counts
    mysql_tables = [
        "Supplier",
        "Product",
        "SupplierProduct",
        "PurchaseOrder",
        "PurchaseOrderItem",
        "StockBatch",
        "Sale",
        "SaleItem",
        "WastageLog",
        "DemandForecast",
        "ReorderSuggestion",
    ]
    print("\n[1] Row Counts — MySQL (grocery_db) & MongoDB (grocery_nosql)")
    for tbl in mysql_tables:
        cur.execute(f"SELECT COUNT(*) FROM {tbl}")
        cnt = cur.fetchone()[0]
        print(f"  MySQL  {tbl:<20s}: {cnt:>8,d}")

    for coll in ("market_prices", "forecast_runs", "audit_log"):
        cnt = mongo_db[coll].count_documents({})
        print(f"  Mongo  {coll:<20s}: {cnt:>8,d}")

    # 2. Reconciliation Checks
    print("\n[2] Denormalized Column Reconciliation Checks")
    cur.execute(
        """
        SELECT COUNT(*) FROM (
          SELECT sb.batch_id,
                 sb.quantity_remaining,
                 sb.quantity_received
                   - COALESCE(si.sold, 0)
                   - COALESCE(wl.wasted, 0) AS expected_remaining
          FROM StockBatch sb
          LEFT JOIN (
            SELECT batch_id, SUM(quantity) AS sold FROM SaleItem GROUP BY batch_id
          ) si ON si.batch_id = sb.batch_id
          LEFT JOIN (
            SELECT batch_id, SUM(quantity) AS wasted FROM WastageLog GROUP BY batch_id
          ) wl ON wl.batch_id = sb.batch_id
          HAVING ABS(sb.quantity_remaining - expected_remaining) > 0.001
        ) diffs
        """
    )
    sb_diffs = cur.fetchone()[0]
    print(f"  StockBatch.quantity_remaining discrepancies      : {sb_diffs}")

    cur.execute(
        """
        SELECT COUNT(*) FROM (
          SELECT poi.po_item_id,
                 poi.quantity_received,
                 COALESCE(SUM(sb.quantity_received + sb.quantity_rejected), 0) AS expected_recv
          FROM PurchaseOrderItem poi
          LEFT JOIN StockBatch sb ON sb.po_item_id = poi.po_item_id
          GROUP BY poi.po_item_id, poi.quantity_received
          HAVING ABS(poi.quantity_received - expected_recv) > 0.001
        ) diffs
        """
    )
    poi_diffs = cur.fetchone()[0]
    print(f"  PurchaseOrderItem.quantity_received discrepancies: {poi_diffs}")

    if sb_diffs != 0 or poi_diffs != 0:
        raise AssertionError(
            f"Reconciliation failed: sb_diffs={sb_diffs}, poi_diffs={poi_diffs}"
        )

    # Check active stock today & near-expiry & multi-batch FEFO readiness
    cur.execute(
        """
        SELECT COUNT(*) AS active_batches,
               SUM(CASE WHEN days_to_expiry BETWEEN 0 AND 2 THEN 1 ELSE 0 END) AS near_expiry_batches
        FROM StockView WHERE quantity_remaining > 0 AND days_to_expiry >= 0
        """
    )
    act_cnt, near_cnt = cur.fetchone()
    cur.execute(
        """
        SELECT COUNT(*) FROM (
          SELECT product_id FROM StockView
          WHERE quantity_remaining > 0 AND days_to_expiry >= 0
          GROUP BY product_id HAVING COUNT(*) >= 2
        ) multi
        """
    )
    multi_cnt = cur.fetchone()[0]
    print(
        f"  Active batches today: {act_cnt} | Near-expiry (0-2d): {near_cnt} "
        f"| Multi-batch FEFO products: {multi_cnt}"
    )

    def print_query(title: str, sql: str, limit: int | None = None):
        print(f"\n--- {title} ---")
        cur.execute(sql)
        cols = [d[0] for d in cur.description]
        rows = cur.fetchall()
        if limit is not None:
            rows = rows[:limit]
        if not rows:
            print("  (0 rows)")
            return
        widths = [max(len(str(c)), *(len(str(r[i])) for r in rows)) for i, c in enumerate(cols)]
        header = "  " + " | ".join(str(c).ljust(widths[i]) for i, c in enumerate(cols))
        print(header)
        print("  " + "-+-".join("-" * w for w in widths))
        for r in rows:
            print("  " + " | ".join(str(r[i]).ljust(widths[i]) for i in range(len(cols))))

    # 3. Views
    print_query(
        "SupplierScoreView (sample top 15 by score)",
        """
        SELECT s.name AS supplier, p.name AS product,
               ROUND(v.pct_grade_a, 2) AS pct_A,
               ROUND(v.rejection_rate, 3) AS rej_rate,
               ROUND(v.on_time_rate, 2) AS on_time,
               ROUND(v.effective_cost, 2) AS eff_cost,
               v.score
        FROM SupplierScoreView v
        JOIN Supplier s ON s.supplier_id = v.supplier_id
        JOIN Product p ON p.product_id = v.product_id
        ORDER BY p.name, v.score DESC
        """,
        limit=15,
    )

    print_query(
        "ProductClassView (all 20 products)",
        """
        SELECT p.name AS product, p.category,
               ROUND(pc.revenue, 2) AS rev_90d,
               pc.abc_class,
               ROUND(pc.cv, 2) AS cv,
               pc.xyz_class
        FROM ProductClassView pc
        JOIN Product p ON p.product_id = pc.product_id
        ORDER BY pc.revenue DESC
        """,
    )

    print_query(
        "ProductProfitView (all 20 products)",
        """
        SELECT product_name, category,
               ROUND(revenue, 2) AS revenue,
               ROUND(cogs, 2) AS cogs,
               ROUND(waste_cost, 2) AS waste_cost,
               ROUND(reject_cost, 2) AS reject_cost,
               ROUND(net_profit, 2) AS net_profit,
               net_margin_pct
        FROM ProductProfitView
        ORDER BY net_profit DESC
        """,
    )

    # 4. Sample Queries 1, 2, 5, 6, 7 from Section 5.9
    print_query(
        "Sample Query 1 — Best-selling source for 'Coriander'",
        """
        SELECT supplier_name, SUM(quantity) AS sold
        FROM SaleDetailView
        WHERE product_name = 'Coriander'
        GROUP BY supplier_id, supplier_name
        ORDER BY sold DESC
        LIMIT 1
        """,
    )

    print_query(
        "Sample Query 2 — Wastage % per supplier",
        """
        SELECT sup.name,
               ROUND(100 * SUM(w.quantity) / SUM(sb.quantity_received), 1) AS wastage_pct
        FROM WastageLog w
        JOIN StockBatch sb ON sb.batch_id = w.batch_id
        JOIN PurchaseOrderItem poi ON poi.po_item_id = sb.po_item_id
        JOIN PurchaseOrder po ON po.po_id = poi.po_id
        JOIN Supplier sup ON sup.supplier_id = po.supplier_id
        GROUP BY sup.supplier_id
        HAVING SUM(w.quantity) > 0
        ORDER BY wastage_pct DESC
        """,
    )

    print_query(
        "Sample Query 5 — Suppliers whose licence expires within 30 days",
        """
        SELECT name, license_valid_until
        FROM Supplier
        WHERE license_valid_until <= CURDATE() + INTERVAL 30 DAY
        """,
    )

    print_query(
        "Sample Query 6 — Wastage cost as % of revenue by XYZ class",
        """
        SELECT pc.xyz_class,
               COUNT(*) AS products,
               ROUND(100 * SUM(pp.waste_cost) / NULLIF(SUM(pp.revenue), 0), 1) AS waste_pct_of_revenue
        FROM ProductClassView pc
        JOIN ProductProfitView pp ON pp.product_id = pc.product_id
        GROUP BY pc.xyz_class
        ORDER BY pc.xyz_class
        """,
    )

    print_query(
        "Sample Query 7 — Class A products below store average net margin",
        """
        SELECT pp.product_name, pp.revenue, pp.net_profit, pp.net_margin_pct
        FROM ProductProfitView pp
        JOIN ProductClassView pc ON pc.product_id = pp.product_id
        WHERE pc.abc_class = 'A'
          AND pp.net_margin_pct < (
            SELECT 100 * SUM(net_profit) / NULLIF(SUM(revenue), 0)
            FROM ProductProfitView
          )
        ORDER BY pp.net_margin_pct
        """,
    )
    print("\n" + "=" * 78)


# ---------------------------------------------------------------------------
# Entry Point
# ---------------------------------------------------------------------------

def main() -> int:
    random.seed(SEED)
    py_rng = random.Random(SEED)
    np.random.seed(SEED)
    rng = np.random.default_rng(SEED)
    fake = Faker("en_IN")
    Faker.seed(SEED)

    today = datetime.date.today()

    print("1/5 Resetting MySQL schema from db/schema.sql...")
    reset_mysql_schema()

    print("2/5 Clearing MongoDB collections (market_prices, forecast_runs, audit_log)...")
    mongo_client, mongo_db = get_mongo_db()
    for coll in ("market_prices", "forecast_runs", "audit_log"):
        mongo_db[coll].delete_many({})

    conn = get_mysql_conn()
    cur = conn.cursor()
    try:
        print("3/5 Seeding master data (6 suppliers, 20 products, SupplierProduct)...")
        _, _, products_by_id = seed_master_data(cur, fake, today, rng)
        conn.commit()

        print("4/5 Populating MongoDB market_prices (210 days x 20 products)...")
        mp_count = populate_market_prices(mongo_db, products_by_id, today, rng)
        print(f"    Inserted {mp_count:,d} market_prices documents.")

        print(f"5/5 Running {SIM_DAYS}-day chronological store simulation up to {today}...")
        run_simulation(conn, cur, mongo_db, products_by_id, today, rng, py_rng)

        print_verification_report(cur, mongo_db)
    finally:
        cur.close()
        conn.close()
        mongo_client.close()

    return 0


if __name__ == "__main__":
    sys.exit(main())
