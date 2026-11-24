"""
ml/backtest_experiment.py
Phase 3 — 28-Day Held-Out Policy Backtest Experiment (Section 7.4).

Replays the exact 28-day held-out validation period (CURDATE() - 28 .. CURDATE() - 1)
day-by-day for all 20 products under two inventory policies using FEFO batch
consumption, supplier lead times, MOQs, shelf-life expiry write-offs, and unit
costs from MySQL:
  Policy 1: Fixed Reorder-Level (ROP, Q) based on pre-holdout historical mean demand.
  Policy 2: Forecast-Driven ABC-Weighted Policy (Section 7.3 formula) using gbm
            forecasts in DemandForecast and MAE from ForecastAccuracyView.

Saves structured comparison results to docs/backtest_results.json and prints a summary.
"""

from __future__ import annotations

import copy
import datetime
import json
import math
import os
import ssl
import sys
from collections import defaultdict
from pathlib import Path

# Python 3.15 + mysql-connector-python compatibility shim
for _attr in ("PROTOCOL_TLSv1", "PROTOCOL_TLSv1_1", "PROTOCOL_TLSv1_2"):
    if not hasattr(ssl, _attr):
        setattr(ssl, _attr, getattr(ssl, "PROTOCOL_TLS", None))

import mysql.connector
import numpy as np
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
DOCS_DIR = ROOT_DIR / "docs"
OUTPUT_PATH = DOCS_DIR / "backtest_results.json"

load_dotenv(ROOT_DIR / ".env")

MYSQL_HOST = os.getenv("MYSQL_HOST", "localhost")
MYSQL_USER = os.getenv("MYSQL_USER", "root")
MYSQL_PASSWORD = os.getenv("MYSQL_PASSWORD", "")
MYSQL_DB = os.getenv("MYSQL_DB", "grocery_db")

VAL_DAYS = 28
REVIEW_DAYS = 2
SERVICE_FACTORS = {"A": 2.0, "B": 1.6, "C": 1.0}


def get_mysql_conn():
    conn = mysql.connector.connect(
        host=MYSQL_HOST,
        user=MYSQL_USER,
        password=MYSQL_PASSWORD,
        database=MYSQL_DB,
    )
    conn.autocommit = False
    return conn


def simulate_product_policy(
    policy_name: str,
    dates: list[datetime.date],
    actual_demand: dict[datetime.date, float],
    initial_batches: list[dict],
    initial_deliveries: dict[datetime.date, list[dict]],
    shelf_life_days: int,
    lead_time_days: int,
    moq: float,
    unit_cost: float,
    pre_mean: float,
    abc_class: str,
    mae: float,
    gbm_forecasts: dict[datetime.date, float],
) -> dict:
    """Replay 28 days for one product under FEFO batch accounting."""
    batches = copy.deepcopy(initial_batches)
    batches.sort(key=lambda b: b["expiry_date"])
    deliveries: dict[datetime.date, list[dict]] = defaultdict(list)
    for d_arr, items in initial_deliveries.items():
        for it in items:
            deliveries[d_arr].append(dict(it))

    on_order = sum(
        it["qty"] for d_arr, items in deliveries.items() if d_arr >= dates[0] for it in items
    )

    # Policy 1 static parameters from pre-holdout mean
    fixed_rop = pre_mean * (lead_time_days + 1.5)
    fixed_order_qty = float(
        max(moq, math.ceil((pre_mean * (lead_time_days + 2.5)) / moq) * moq)
    ) if pre_mean > 0 else 0.0

    # Policy 2 Section 7.3 parameters
    cover_days = min(lead_time_days + REVIEW_DAYS, shelf_life_days)
    service_factor = SERVICE_FACTORS.get(abc_class, 1.0)
    safety_stock = service_factor * mae * math.sqrt(cover_days)

    total_wastage_qty = 0.0
    total_wastage_cost = 0.0
    total_stockout_days = 0
    total_unmet_qty = 0.0
    total_demand_qty = 0.0
    total_sold_qty = 0.0
    total_ordered_qty = 0.0
    total_orders_placed = 0
    daily_stock_levels: list[float] = []

    for d in dates:
        # 1. Start of day: expire batches with expiry_date < d
        still_active = []
        for b in batches:
            if b["remaining"] <= 0:
                continue
            if b["expiry_date"] < d:
                w_qty = b["remaining"]
                total_wastage_qty += w_qty
                total_wastage_cost += w_qty * b["unit_cost"]
            else:
                still_active.append(b)
        batches = still_active

        # 2. Receive deliveries scheduled for d
        for dlv in deliveries.pop(d, []):
            qty_in = dlv["qty"]
            on_order = max(0.0, on_order - qty_in)
            batches.append(
                {
                    "expiry_date": d + datetime.timedelta(days=shelf_life_days),
                    "remaining": qty_in,
                    "unit_cost": dlv["unit_cost"],
                }
            )
        batches.sort(key=lambda b: b["expiry_date"])

        # 3. Serve actual daily demand via FEFO
        demand = actual_demand.get(d, 0.0)
        total_demand_qty += demand
        need = demand
        for b in batches:
            if need <= 0:
                break
            if b["remaining"] <= 0:
                continue
            take = min(need, b["remaining"])
            b["remaining"] -= take
            need -= take
            total_sold_qty += take

        if need > 1e-6:
            total_stockout_days += 1
            total_unmet_qty += need

        # 4. End-of-day usable stock
        usable = sum(b["remaining"] for b in batches if b["remaining"] > 0 and b["expiry_date"] >= d)
        daily_stock_levels.append(usable)

        # 5. End-of-day replenishment check
        if policy_name == "fixed_reorder_level":
            if fixed_order_qty > 0 and (usable + on_order) <= fixed_rop:
                arr_date = d + datetime.timedelta(days=lead_time_days)
                deliveries[arr_date].append({"qty": fixed_order_qty, "unit_cost": unit_cost})
                on_order += fixed_order_qty
                total_ordered_qty += fixed_order_qty
                total_orders_placed += 1
        elif policy_name == "forecast_abc_weighted":
            demand_cover = sum(
                gbm_forecasts.get(d + datetime.timedelta(days=offset), pre_mean)
                for offset in range(cover_days)
            )
            order_need = demand_cover + safety_stock - usable - on_order
            if order_need > 0:
                order_qty = float(math.ceil(order_need / moq) * moq)
                arr_date = d + datetime.timedelta(days=lead_time_days)
                deliveries[arr_date].append({"qty": order_qty, "unit_cost": unit_cost})
                on_order += order_qty
                total_ordered_qty += order_qty
                total_orders_placed += 1
        else:
            raise ValueError(f"Unknown policy: {policy_name}")

    avg_daily_stock = float(np.mean(daily_stock_levels)) if daily_stock_levels else 0.0
    service_level_pct = (
        round(100.0 * total_sold_qty / total_demand_qty, 2) if total_demand_qty > 0 else 100.0
    )

    return {
        "wastage_qty": round(total_wastage_qty, 2),
        "wastage_cost": round(total_wastage_cost, 2),
        "stockout_days": int(total_stockout_days),
        "unmet_demand_qty": round(total_unmet_qty, 2),
        "avg_daily_stock": round(avg_daily_stock, 2),
        "ordered_qty": round(total_ordered_qty, 2),
        "orders_placed": int(total_orders_placed),
        "service_level_pct": service_level_pct,
    }


def main() -> int:
    conn = get_mysql_conn()
    cur = conn.cursor(dictionary=True)

    try:
        cur.execute("SELECT CURDATE() AS curdate")
        curdate: datetime.date = cur.fetchone()["curdate"]
        val_start = curdate - datetime.timedelta(days=VAL_DAYS)
        val_end = curdate - datetime.timedelta(days=1)
        val_dates = [val_start + datetime.timedelta(days=i) for i in range(VAL_DAYS)]

        # 1. Load Products
        cur.execute(
            "SELECT product_id, name, category, unit, shelf_life_days, selling_price "
            "FROM Product ORDER BY product_id"
        )
        products = cur.fetchall()

        # 2. Load DailyProductSalesView
        cur.execute("SELECT product_id, sale_date, qty_sold FROM DailyProductSalesView")
        sales_rows = cur.fetchall()
        sales_by_prod: dict[int, dict[datetime.date, float]] = defaultdict(dict)
        min_sale_date = curdate
        for r in sales_rows:
            sd = r["sale_date"]
            if sd < min_sale_date:
                min_sale_date = sd
            sales_by_prod[r["product_id"]][sd] = float(r["qty_sold"])

        pre_days_count = max(1, (val_start - min_sale_date).days)
        pre_dates = [min_sale_date + datetime.timedelta(days=i) for i in range(pre_days_count)]

        # 3. Load best eligible supplier per product (matches GenerateReorderSuggestions)
        best_supplier: dict[int, dict] = {}
        for p in products:
            pid = p["product_id"]
            cur.execute(
                """
                SELECT sc.supplier_id, s.name AS supplier_name, s.lead_time_days,
                       sp.min_order_qty, sp.agreed_price
                FROM SupplierScoreView sc
                JOIN Supplier s ON s.supplier_id = sc.supplier_id
                JOIN SupplierProduct sp ON sp.supplier_id = sc.supplier_id
                                        AND sp.product_id = sc.product_id
                WHERE sc.product_id = %s
                  AND s.status = 'ACTIVE'
                  AND s.license_valid_until >= CURDATE()
                ORDER BY sc.score DESC, sc.effective_cost ASC
                LIMIT 1
                """,
                (pid,),
            )
            row = cur.fetchone()
            if row is None:
                raise RuntimeError(f"No eligible active supplier found for product_id={pid}")
            best_supplier[pid] = {
                "supplier_id": int(row["supplier_id"]),
                "supplier_name": row["supplier_name"],
                "lead_time_days": int(row["lead_time_days"]),
                "moq": float(row["min_order_qty"]),
                "unit_cost": float(row["agreed_price"]),
            }

        # 4. Load ABC-XYZ classes & GBM MAE
        cur.execute("SELECT product_id, abc_class, xyz_class FROM ProductClassView")
        class_map = {
            r["product_id"]: {"abc": r["abc_class"], "xyz": r["xyz_class"]}
            for r in cur.fetchall()
        }

        cur.execute(
            "SELECT product_id, mae FROM ForecastAccuracyView WHERE model_name = 'gbm'"
        )
        mae_map = {r["product_id"]: float(r["mae"]) for r in cur.fetchall()}

        # 5. Load latest GBM DemandForecast rows (held-out + CURDATE()+ future lookahead)
        cur.execute(
            """
            SELECT df.product_id, df.target_date, df.predicted_qty
            FROM DemandForecast df
            JOIN (
                SELECT product_id, MAX(generated_at) AS max_gen
                FROM DemandForecast
                WHERE model_name = 'gbm'
                GROUP BY product_id
            ) latest ON latest.product_id = df.product_id AND latest.max_gen = df.generated_at
            WHERE df.model_name = 'gbm'
            """
        )
        gbm_forecasts: dict[int, dict[datetime.date, float]] = defaultdict(dict)
        for r in cur.fetchall():
            gbm_forecasts[r["product_id"]][r["target_date"]] = float(r["predicted_qty"])
        if not gbm_forecasts:
            raise RuntimeError("No gbm forecasts found in DemandForecast. Run ml/forecast_pipeline.py first.")

        # 6. Reconstruct exact starting batches & in-transit POs at val_start from MySQL
        cur.execute(
            """
            SELECT sb.batch_id, poi.product_id, sb.received_on, sb.expiry_date,
                   sb.quantity_received, sb.unit_cost, po.order_date,
                   COALESCE(si_pre.sold_pre, 0) AS sold_pre,
                   COALESCE(wl_pre.wasted_pre, 0) AS wasted_pre
            FROM StockBatch sb
            JOIN PurchaseOrderItem poi ON poi.po_item_id = sb.po_item_id
            JOIN PurchaseOrder po ON po.po_id = poi.po_id
            LEFT JOIN (
                SELECT si.batch_id, SUM(si.quantity) AS sold_pre
                FROM SaleItem si
                JOIN Sale s ON s.sale_id = si.sale_id
                WHERE DATE(s.sold_at) < %s
                GROUP BY si.batch_id
            ) si_pre ON si_pre.batch_id = sb.batch_id
            LEFT JOIN (
                SELECT wl.batch_id, SUM(wl.quantity) AS wasted_pre
                FROM WastageLog wl
                WHERE DATE(wl.logged_at) < %s
                GROUP BY wl.batch_id
            ) wl_pre ON wl_pre.batch_id = sb.batch_id
            WHERE sb.expiry_date >= %s
              AND (sb.received_on < %s OR (po.order_date < %s AND sb.received_on >= %s))
            ORDER BY sb.expiry_date, sb.batch_id
            """,
            (val_start, val_start, val_start, val_start, val_start, val_start),
        )
        init_batches_by_prod: dict[int, list[dict]] = defaultdict(list)
        init_deliveries_by_prod: dict[int, dict[datetime.date, list[dict]]] = defaultdict(
            lambda: defaultdict(list)
        )
        for r in cur.fetchall():
            pid = r["product_id"]
            if r["received_on"] < val_start:
                rem = float(r["quantity_received"]) - float(r["sold_pre"]) - float(r["wasted_pre"])
                if rem > 1e-6:
                    init_batches_by_prod[pid].append(
                        {
                            "expiry_date": r["expiry_date"],
                            "remaining": round(rem, 2),
                            "unit_cost": float(r["unit_cost"]),
                        }
                    )
            else:
                init_deliveries_by_prod[pid][r["received_on"]].append(
                    {
                        "qty": float(r["quantity_received"]),
                        "unit_cost": float(r["unit_cost"]),
                    }
                )

        # 7. Run 28-day replay for both policies across all 20 products
        per_product_results = []
        agg = {
            "fixed_reorder_level": defaultdict(float),
            "forecast_abc_weighted": defaultdict(float),
        }

        for p in products:
            pid = p["product_id"]
            sup = best_supplier[pid]
            cls = class_map.get(pid, {"abc": "C", "xyz": "Z"})
            mae = mae_map.get(pid, 0.0)
            prod_sales = sales_by_prod[pid]
            pre_mean = float(np.mean([prod_sales.get(d, 0.0) for d in pre_dates]))
            holdout_actual = {d: prod_sales.get(d, 0.0) for d in val_dates}

            res_p1 = simulate_product_policy(
                policy_name="fixed_reorder_level",
                dates=val_dates,
                actual_demand=holdout_actual,
                initial_batches=init_batches_by_prod[pid],
                initial_deliveries=init_deliveries_by_prod[pid],
                shelf_life_days=int(p["shelf_life_days"]),
                lead_time_days=sup["lead_time_days"],
                moq=sup["moq"],
                unit_cost=sup["unit_cost"],
                pre_mean=pre_mean,
                abc_class=cls["abc"],
                mae=mae,
                gbm_forecasts=gbm_forecasts[pid],
            )
            res_p2 = simulate_product_policy(
                policy_name="forecast_abc_weighted",
                dates=val_dates,
                actual_demand=holdout_actual,
                initial_batches=init_batches_by_prod[pid],
                initial_deliveries=init_deliveries_by_prod[pid],
                shelf_life_days=int(p["shelf_life_days"]),
                lead_time_days=sup["lead_time_days"],
                moq=sup["moq"],
                unit_cost=sup["unit_cost"],
                pre_mean=pre_mean,
                abc_class=cls["abc"],
                mae=mae,
                gbm_forecasts=gbm_forecasts[pid],
            )

            for key, res in (("fixed_reorder_level", res_p1), ("forecast_abc_weighted", res_p2)):
                agg[key]["total_wastage_qty"] += res["wastage_qty"]
                agg[key]["total_wastage_cost"] += res["wastage_cost"]
                agg[key]["total_stockout_days"] += res["stockout_days"]
                agg[key]["total_unmet_demand_qty"] += res["unmet_demand_qty"]
                agg[key]["sum_avg_daily_stock"] += res["avg_daily_stock"]
                agg[key]["total_ordered_qty"] += res["ordered_qty"]
                agg[key]["total_orders_placed"] += res["orders_placed"]

            per_product_results.append(
                {
                    "product_id": pid,
                    "product_name": p["name"],
                    "category": p["category"],
                    "unit": p["unit"],
                    "shelf_life_days": int(p["shelf_life_days"]),
                    "abc_class": cls["abc"],
                    "xyz_class": cls["xyz"],
                    "lead_time_days": sup["lead_time_days"],
                    "moq": sup["moq"],
                    "unit_cost": sup["unit_cost"],
                    "pre_holdout_mean_daily": round(pre_mean, 2),
                    "gbm_mae": round(mae, 4),
                    "fixed_reorder_level": res_p1,
                    "forecast_abc_weighted": res_p2,
                }
            )

        n_prods = max(1, len(products))
        summary = {}
        for key in ("fixed_reorder_level", "forecast_abc_weighted"):
            d_agg = agg[key]
            summary[key] = {
                "total_wastage_qty": round(d_agg["total_wastage_qty"], 2),
                "total_wastage_cost_inr": round(d_agg["total_wastage_cost"], 2),
                "total_stockout_days": int(d_agg["total_stockout_days"]),
                "total_unmet_demand_qty": round(d_agg["total_unmet_demand_qty"], 2),
                "avg_daily_stock_held_total": round(d_agg["sum_avg_daily_stock"], 2),
                "avg_daily_stock_held_per_product": round(d_agg["sum_avg_daily_stock"] / n_prods, 2),
                "total_ordered_qty": round(d_agg["total_ordered_qty"], 2),
                "total_orders_placed": int(d_agg["total_orders_placed"]),
            }

        p1 = summary["fixed_reorder_level"]
        p2 = summary["forecast_abc_weighted"]

        def pct_change(new_v: float, old_v: float) -> float | None:
            if old_v == 0:
                return None
            return round(100.0 * (new_v - old_v) / old_v, 2)

        comparison = {
            "wastage_qty_delta": round(p2["total_wastage_qty"] - p1["total_wastage_qty"], 2),
            "wastage_qty_change_pct": pct_change(p2["total_wastage_qty"], p1["total_wastage_qty"]),
            "wastage_cost_delta_inr": round(p2["total_wastage_cost_inr"] - p1["total_wastage_cost_inr"], 2),
            "wastage_cost_change_pct": pct_change(p2["total_wastage_cost_inr"], p1["total_wastage_cost_inr"]),
            "stockout_days_delta": int(p2["total_stockout_days"] - p1["total_stockout_days"]),
            "stockout_days_change_pct": pct_change(p2["total_stockout_days"], p1["total_stockout_days"]),
            "avg_daily_stock_delta": round(p2["avg_daily_stock_held_total"] - p1["avg_daily_stock_held_total"], 2),
            "avg_daily_stock_change_pct": pct_change(p2["avg_daily_stock_held_total"], p1["avg_daily_stock_held_total"]),
        }

        payload = {
            "generated_at": datetime.datetime.now().isoformat(),
            "holdout_window": {
                "start": val_start.isoformat(),
                "end": val_end.isoformat(),
                "days": VAL_DAYS,
            },
            "review_days": REVIEW_DAYS,
            "service_factors": SERVICE_FACTORS,
            "summary": summary,
            "comparison": comparison,
            "per_product": per_product_results,
        }

        DOCS_DIR.mkdir(parents=True, exist_ok=True)
        with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)

        # Print clean comparison summary
        print("=" * 78)
        print("PHASE 3 — 28-DAY HELD-OUT POLICY BACKTEST COMPARISON (SECTION 7.4)")
        print("=" * 78)
        print(f"Holdout Window: {val_start} to {val_end} ({VAL_DAYS} days, 20 products)")
        print(f"Saved JSON to : {OUTPUT_PATH}")
        print()
        print(f"{'Metric':<34s} | {'Fixed ROP':>13s} | {'Forecast+ABC':>13s} | {'Delta / %':>14s}")
        print("-" * 78)
        rows_print = [
            (
                "Total Wastage Qty",
                f"{p1['total_wastage_qty']:.2f}",
                f"{p2['total_wastage_qty']:.2f}",
                f"{comparison['wastage_qty_delta']:+.2f} ({comparison['wastage_qty_change_pct'] or 0:+.1f}%)",
            ),
            (
                "Total Wastage Cost (INR)",
                f"{p1['total_wastage_cost_inr']:,.2f}",
                f"{p2['total_wastage_cost_inr']:,.2f}",
                f"{comparison['wastage_cost_delta_inr']:+,.2f} ({comparison['wastage_cost_change_pct'] or 0:+.1f}%)",
            ),
            (
                "Total Stock-Out Days",
                f"{p1['total_stockout_days']}",
                f"{p2['total_stockout_days']}",
                f"{comparison['stockout_days_delta']:+d} ({comparison['stockout_days_change_pct'] or 0:+.1f}%)",
            ),
            (
                "Total Unmet Demand Qty",
                f"{p1['total_unmet_demand_qty']:.2f}",
                f"{p2['total_unmet_demand_qty']:.2f}",
                f"{p2['total_unmet_demand_qty'] - p1['total_unmet_demand_qty']:+.2f}",
            ),
            (
                "Avg Daily Stock Held (total)",
                f"{p1['avg_daily_stock_held_total']:.2f}",
                f"{p2['avg_daily_stock_held_total']:.2f}",
                f"{comparison['avg_daily_stock_delta']:+.2f} ({comparison['avg_daily_stock_change_pct'] or 0:+.1f}%)",
            ),
            (
                "Avg Daily Stock / Product",
                f"{p1['avg_daily_stock_held_per_product']:.2f}",
                f"{p2['avg_daily_stock_held_per_product']:.2f}",
                f"{p2['avg_daily_stock_held_per_product'] - p1['avg_daily_stock_held_per_product']:+.2f}",
            ),
        ]
        for label, v1, v2, dlt in rows_print:
            print(f"{label:<34s} | {v1:>13s} | {v2:>13s} | {dlt:>14s}")
        print("=" * 78)

    finally:
        cur.close()
        conn.close()

    return 0


if __name__ == "__main__":
    sys.exit(main())
