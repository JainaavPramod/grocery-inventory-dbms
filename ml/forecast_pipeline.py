"""
ml/forecast_pipeline.py
Phase 3 — ML Demand Forecasting Pipeline & In-Database Replenishment Trigger.

Idempotent pipeline that:
1. Clears previous DemandForecast rows, PENDING ReorderSuggestion rows, and MongoDB forecast_runs.
2. Pulls 180 days of daily sales from MySQL DailyProductSalesView (zero-filled),
   Product prices from MySQL, and mandi modal_price from MongoDB market_prices
   (both historical and next 14 days).
3. Engineers calendar, festival (matching scripts/seed_data.py), lag, rolling, and price features.
4. Evaluates seasonal_naive, moving_average, and scikit-learn GradientBoostingRegressor
   using strict non-shuffled expanding walk-forward validation on the 28-day held-out window
   strictly before CURDATE().
5. Writes 28-day validation forecasts and refitted 14-day recursive future forecasts to MySQL
   DemandForecast, logs run metadata to MongoDB forecast_runs, invokes
   CALL GenerateReorderSuggestions('gbm', 2), and logs the run to MongoDB audit_log.
"""

from __future__ import annotations

import datetime
import os
import ssl
import sys
from pathlib import Path

# Python 3.15 + mysql-connector-python compatibility shim
for _attr in ("PROTOCOL_TLSv1", "PROTOCOL_TLSv1_1", "PROTOCOL_TLSv1_2"):
    if not hasattr(ssl, _attr):
        setattr(ssl, _attr, getattr(ssl, "PROTOCOL_TLS", None))

import mysql.connector
import numpy as np
import pandas as pd
from dotenv import load_dotenv
from pymongo import MongoClient
from sklearn.ensemble import GradientBoostingRegressor

ROOT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(ROOT_DIR / ".env")

MYSQL_HOST = os.getenv("MYSQL_HOST", "localhost")
MYSQL_USER = os.getenv("MYSQL_USER", "root")
MYSQL_PASSWORD = os.getenv("MYSQL_PASSWORD", "")
MYSQL_DB = os.getenv("MYSQL_DB", "grocery_db")
MONGO_URI = os.getenv("MONGO_URI", "mongodb://localhost:27017")
MONGO_DB = os.getenv("MONGO_DB", "grocery_nosql")

HISTORY_DAYS = 180
VAL_DAYS = 28
FORECAST_HORIZON_DAYS = 14
REVIEW_DAYS = 2
RANDOM_STATE = 42

# Exact festival day-offset windows from scripts/seed_data.py (relative to seed reference date)
FESTIVAL_WINDOWS = [
    (145, 148),
    (95, 98),
    (46, 50),
    (16, 20),
]

FEATURES = [
    "day_of_week",
    "is_weekend",
    "is_festival",
    "lag_1",
    "lag_7",
    "lag_14",
    "rolling_mean_7",
    "rolling_mean_28",
    "selling_price",
    "mandi_modal_price",
]

GBM_PARAMS = {
    "n_estimators": 120,
    "learning_rate": 0.05,
    "max_depth": 3,
    "min_samples_leaf": 5,
    "subsample": 0.85,
    "loss": "squared_error",
    "random_state": RANDOM_STATE,
}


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


def is_festival_flag(target_date: datetime.date, ref_date: datetime.date) -> int:
    days_ago = (ref_date - target_date).days
    for lo, hi in FESTIVAL_WINDOWS:
        if lo <= days_ago <= hi:
            return 1
    return 0


def clip_round(val: float) -> float:
    return round(max(0.0, float(val)), 2)


def compute_metrics(actuals: np.ndarray, preds: np.ndarray) -> tuple[float, float | None]:
    abs_err = np.abs(preds - actuals)
    mae = float(np.mean(abs_err))
    total_actual = float(np.sum(actuals))
    wape = float(np.sum(abs_err) / total_actual) if total_actual > 0 else None
    return round(mae, 4), (round(wape, 4) if wape is not None else None)


def build_feature_frame(
    dates: list[datetime.date],
    qty_series: np.ndarray,
    selling_price: float,
    price_lookup: dict[datetime.date, float],
    fallback_modal_price: float,
    festival_ref_date: datetime.date,
) -> pd.DataFrame:
    s = pd.Series(qty_series, dtype=float)
    df = pd.DataFrame({"date": dates, "qty": qty_series})
    df["day_of_week"] = [d.weekday() for d in dates]
    df["is_weekend"] = [1 if d.weekday() >= 5 else 0 for d in dates]
    df["is_festival"] = [is_festival_flag(d, festival_ref_date) for d in dates]
    df["lag_1"] = s.shift(1)
    df["lag_7"] = s.shift(7)
    df["lag_14"] = s.shift(14)
    df["rolling_mean_7"] = s.shift(1).rolling(7).mean()
    df["rolling_mean_28"] = s.shift(1).rolling(28).mean()
    df["selling_price"] = float(selling_price)
    df["mandi_modal_price"] = [
        float(price_lookup.get(d, fallback_modal_price)) for d in dates
    ]
    return df


def walk_forward_validate_gbm(df: pd.DataFrame, val_start: datetime.date) -> np.ndarray:
    """
    Expanding-window walk-forward validation over the 28-day held-out period.
    Splits the 28 validation days into 4 non-overlapping 7-day folds; for each fold,
    trains strictly on rows with date < fold_start (after dropping initial 28 lag/rolling NaNs).
    """
    val_mask = df["date"] >= val_start
    val_indices = df.index[val_mask].tolist()
    preds = np.zeros(len(val_indices), dtype=float)

    fold_size = 7
    for offset in range(0, len(val_indices), fold_size):
        fold_idx = val_indices[offset : offset + fold_size]
        fold_start_date = df.loc[fold_idx[0], "date"]

        train_df = df[(df["date"] < fold_start_date)].dropna(subset=FEATURES)
        X_train = train_df[FEATURES].to_numpy(dtype=float)
        y_train = train_df["qty"].to_numpy(dtype=float)

        X_test = df.loc[fold_idx, FEATURES].to_numpy(dtype=float)
        model = GradientBoostingRegressor(**GBM_PARAMS)
        model.fit(X_train, y_train)
        fold_preds = model.predict(X_test)
        preds[offset : offset + len(fold_idx)] = [clip_round(p) for p in fold_preds]

    return preds


def forecast_future_recursive(
    hist_qty: list[float],
    future_dates: list[datetime.date],
    gbm_model: GradientBoostingRegressor,
    selling_price: float,
    price_lookup: dict[datetime.date, float],
    fallback_modal_price: float,
    festival_ref_date: datetime.date,
) -> dict[str, list[float]]:
    """Generate 14-day recursive future predictions for all 3 models."""
    buf_gbm = list(hist_qty)
    buf_sn = list(hist_qty)
    buf_ma = list(hist_qty)

    out_gbm: list[float] = []
    out_sn: list[float] = []
    out_ma: list[float] = []

    for d in future_dates:
        # 1. seasonal_naive: same weekday 7 days prior
        sn_pred = clip_round(buf_sn[-7])
        out_sn.append(sn_pred)
        buf_sn.append(sn_pred)

        # 2. moving_average: trailing 7-day mean
        ma_pred = clip_round(np.mean(buf_ma[-7:]))
        out_ma.append(ma_pred)
        buf_ma.append(ma_pred)

        # 3. gbm: recursive feature row
        row = pd.DataFrame(
            [
                {
                    "day_of_week": d.weekday(),
                    "is_weekend": 1 if d.weekday() >= 5 else 0,
                    "is_festival": is_festival_flag(d, festival_ref_date),
                    "lag_1": buf_gbm[-1],
                    "lag_7": buf_gbm[-7],
                    "lag_14": buf_gbm[-14],
                    "rolling_mean_7": float(np.mean(buf_gbm[-7:])),
                    "rolling_mean_28": float(np.mean(buf_gbm[-28:])),
                    "selling_price": float(selling_price),
                    "mandi_modal_price": float(price_lookup.get(d, fallback_modal_price)),
                }
            ]
        )
        gbm_pred = clip_round(gbm_model.predict(row[FEATURES].to_numpy(dtype=float))[0])
        out_gbm.append(gbm_pred)
        buf_gbm.append(gbm_pred)

    return {
        "seasonal_naive": out_sn,
        "moving_average": out_ma,
        "gbm": out_gbm,
    }


def main() -> int:
    conn = get_mysql_conn()
    cur = conn.cursor(dictionary=True)
    mongo_client, mongo_db = get_mongo_db()

    try:
        # ------------------------------------------------------------------
        # 1. Idempotency: clear prior forecasts, pending suggestions, runs
        # ------------------------------------------------------------------
        cur.execute("DELETE FROM ReorderSuggestion WHERE status = 'PENDING'")
        cur.execute("DELETE FROM DemandForecast")
        conn.commit()
        mongo_db["forecast_runs"].delete_many({})

        # ------------------------------------------------------------------
        # 2. Load MySQL CURDATE(), products, and DailyProductSalesView
        # ------------------------------------------------------------------
        cur.execute("SELECT CURDATE() AS curdate")
        curdate: datetime.date = cur.fetchone()["curdate"]

        cur.execute(
            "SELECT product_id, name, category, unit, shelf_life_days, selling_price "
            "FROM Product ORDER BY product_id"
        )
        products = cur.fetchall()

        cur.execute(
            "SELECT product_id, sale_date, qty_sold "
            "FROM DailyProductSalesView ORDER BY product_id, sale_date"
        )
        sales_rows = cur.fetchall()
        if not sales_rows:
            raise RuntimeError("DailyProductSalesView returned 0 rows. Run scripts/seed_data.py first.")

        sales_by_prod: dict[int, dict[datetime.date, float]] = {p["product_id"]: {} for p in products}
        max_sale_date = sales_rows[0]["sale_date"]
        for r in sales_rows:
            sd = r["sale_date"]
            if sd > max_sale_date:
                max_sale_date = sd
            sales_by_prod[r["product_id"]][sd] = float(r["qty_sold"])

        # Align 180-day history window ending strictly before CURDATE() (or at max_sale_date)
        hist_end = min(max_sale_date, curdate - datetime.timedelta(days=1))
        hist_start = hist_end - datetime.timedelta(days=HISTORY_DAYS - 1)
        hist_dates = [hist_start + datetime.timedelta(days=i) for i in range(HISTORY_DAYS)]

        val_start = curdate - datetime.timedelta(days=VAL_DAYS)
        val_end = curdate - datetime.timedelta(days=1)
        val_dates = [val_start + datetime.timedelta(days=i) for i in range(VAL_DAYS)]
        future_dates = [curdate + datetime.timedelta(days=i) for i in range(FORECAST_HORIZON_DAYS)]

        # Festival windows in seed_data.py were anchored to the simulation end date (max_sale_date)
        festival_ref_date = max_sale_date

        # ------------------------------------------------------------------
        # 3. Load MongoDB market_prices (historical + 14-day future)
        # ------------------------------------------------------------------
        price_map: dict[int, dict[datetime.date, float]] = {p["product_id"]: {} for p in products}
        for doc in mongo_db["market_prices"].find(
            {}, {"_id": 0, "product_id": 1, "date": 1, "modal_price": 1}
        ):
            pid = int(doc["product_id"])
            if pid in price_map:
                d = datetime.date.fromisoformat(doc["date"])
                price_map[pid][d] = float(doc["modal_price"])

        # ------------------------------------------------------------------
        # 4. Train, walk-forward validate, refit, and forecast per product
        # ------------------------------------------------------------------
        run_ts = datetime.datetime.now()
        ts_tag = run_ts.strftime("%Y%m%d_%H%M%S")
        model_names = ["seasonal_naive", "moving_average", "gbm"]
        run_refs = {m: f"{m}_{ts_tag}" for m in model_names}

        forecast_insert_rows: list[tuple] = []
        per_product_metrics: dict[str, list[dict]] = {m: [] for m in model_names}
        all_actuals: list[np.ndarray] = []
        all_preds: dict[str, list[np.ndarray]] = {m: [] for m in model_names}

        for p in products:
            pid = p["product_id"]
            pname = p["name"]
            selling_price = float(p["selling_price"])
            prod_sales = sales_by_prod[pid]
            prod_prices = price_map[pid]
            fallback_price = (
                float(np.mean(list(prod_prices.values()))) if prod_prices else selling_price * 0.65
            )

            # Zero-fill across full 180-day historical grid
            qty_hist = np.array([prod_sales.get(d, 0.0) for d in hist_dates], dtype=float)
            df = build_feature_frame(
                hist_dates, qty_hist, selling_price, prod_prices, fallback_price, festival_ref_date
            )

            val_actual = df.loc[df["date"] >= val_start, "qty"].to_numpy(dtype=float)
            val_preds = {
                "seasonal_naive": np.array(
                    [clip_round(v) for v in df.loc[df["date"] >= val_start, "lag_7"]],
                    dtype=float,
                ),
                "moving_average": np.array(
                    [clip_round(v) for v in df.loc[df["date"] >= val_start, "rolling_mean_7"]],
                    dtype=float,
                ),
                "gbm": walk_forward_validate_gbm(df, val_start),
            }

            all_actuals.append(val_actual)
            for m in model_names:
                all_preds[m].append(val_preds[m])
                mae, wape = compute_metrics(val_actual, val_preds[m])
                per_product_metrics[m].append(
                    {
                        "product_id": pid,
                        "product_name": pname,
                        "category": p["category"],
                        "mae": mae,
                        "wape": wape,
                    }
                )
                for target_d, pred_v in zip(val_dates, val_preds[m]):
                    forecast_insert_rows.append(
                        (pid, target_d, float(pred_v), m, run_refs[m])
                    )

            # Refit GBM on the full 180-day history and generate 14-day recursive forecasts
            full_train = df.dropna(subset=FEATURES)
            gbm_full = GradientBoostingRegressor(**GBM_PARAMS)
            gbm_full.fit(
                full_train[FEATURES].to_numpy(dtype=float),
                full_train["qty"].to_numpy(dtype=float),
            )

            future_preds = forecast_future_recursive(
                qty_hist.tolist(),
                future_dates,
                gbm_full,
                selling_price,
                prod_prices,
                fallback_price,
                festival_ref_date,
            )
            for m in model_names:
                for target_d, pred_v in zip(future_dates, future_preds[m]):
                    forecast_insert_rows.append(
                        (pid, target_d, float(pred_v), m, run_refs[m])
                    )

        # ------------------------------------------------------------------
        # 5. Persist forecasts to MySQL DemandForecast
        # ------------------------------------------------------------------
        cur.executemany(
            """
            INSERT INTO DemandForecast (product_id, target_date, predicted_qty, model_name, run_ref)
            VALUES (%s, %s, %s, %s, %s)
            """,
            forecast_insert_rows,
        )
        conn.commit()

        # ------------------------------------------------------------------
        # 6. Compute overall metrics & write MongoDB forecast_runs
        # ------------------------------------------------------------------
        flat_actuals = np.concatenate(all_actuals)
        overall_summary: dict[str, dict] = {}
        for m in model_names:
            flat_preds = np.concatenate(all_preds[m])
            ov_mae, ov_wape = compute_metrics(flat_actuals, flat_preds)
            overall_summary[m] = {"overall_mae": ov_mae, "overall_wape": ov_wape}

        gbm_mae = overall_summary["gbm"]["overall_mae"]
        gbm_wape = overall_summary["gbm"]["overall_wape"]

        run_docs = []
        for m in model_names:
            hyperparams = (
                GBM_PARAMS
                if m == "gbm"
                else ({"lag_days": 7} if m == "seasonal_naive" else {"window_days": 7})
            )
            baseline_comp = {
                "vs_seasonal_naive_mae_diff": round(
                    overall_summary[m]["overall_mae"] - overall_summary["seasonal_naive"]["overall_mae"],
                    4,
                ),
                "vs_moving_average_mae_diff": round(
                    overall_summary[m]["overall_mae"] - overall_summary["moving_average"]["overall_mae"],
                    4,
                ),
                "gbm_overall_mae": gbm_mae,
                "gbm_overall_wape": gbm_wape,
            }
            run_docs.append(
                {
                    "run_ref": run_refs[m],
                    "model_name": m,
                    "timestamp": run_ts.isoformat(),
                    "history_window": {"start": hist_start.isoformat(), "end": hist_end.isoformat(), "days": HISTORY_DAYS},
                    "validation_window": {"start": val_start.isoformat(), "end": val_end.isoformat(), "days": VAL_DAYS},
                    "forecast_window": {"start": future_dates[0].isoformat(), "end": future_dates[-1].isoformat(), "days": FORECAST_HORIZON_DAYS},
                    "features": FEATURES if m == "gbm" else (["lag_7"] if m == "seasonal_naive" else ["rolling_mean_7"]),
                    "hyperparameters": hyperparams,
                    "overall_mae": overall_summary[m]["overall_mae"],
                    "overall_wape": overall_summary[m]["overall_wape"],
                    "per_product": per_product_metrics[m],
                    "baseline_comparison": baseline_comp,
                }
            )
        mongo_db["forecast_runs"].insert_many(run_docs)

        # ------------------------------------------------------------------
        # 7. Call GenerateReorderSuggestions('gbm', 2) & log to audit_log
        # ------------------------------------------------------------------
        cur.execute("CALL GenerateReorderSuggestions(%s, %s)", ("gbm", REVIEW_DAYS))
        try:
            while cur.nextset():
                pass
        except mysql.connector.Error:
            pass
        conn.commit()

        cur.execute("SELECT COUNT(*) AS cnt FROM ReorderSuggestion WHERE status = 'PENDING'")
        pending_count = int(cur.fetchone()["cnt"])

        mongo_db["audit_log"].insert_one(
            {
                "actor": "ml_forecast_pipeline",
                "action": "FORECAST_AND_REORDER_RUN",
                "entity": "DemandForecast",
                "entity_id": run_refs["gbm"],
                "timestamp": datetime.datetime.now().isoformat(),
                "details": {
                    "run_refs": run_refs,
                    "forecast_rows_inserted": len(forecast_insert_rows),
                    "overall_metrics": overall_summary,
                    "reorder_model": "gbm",
                    "review_days": REVIEW_DAYS,
                    "pending_suggestions_generated": pending_count,
                },
            }
        )

        # Print clean summary
        print("=" * 72)
        print("PHASE 3 — DEMAND FORECASTING PIPELINE COMPLETE")
        print("=" * 72)
        print(f"History window   : {hist_start} to {hist_end} ({HISTORY_DAYS} days)")
        print(f"Validation window: {val_start} to {val_end} ({VAL_DAYS} days, walk-forward)")
        print(f"Future horizon   : {future_dates[0]} to {future_dates[-1]} ({FORECAST_HORIZON_DAYS} days)")
        print(f"DemandForecast rows inserted: {len(forecast_insert_rows):,d}")
        print(f"PENDING ReorderSuggestions  : {pending_count}")
        print("\nOverall 28-Day Held-Out Accuracy:")
        for m in model_names:
            ov = overall_summary[m]
            wape_pct = f"{ov['overall_wape'] * 100:.2f}%" if ov["overall_wape"] is not None else "N/A"
            print(f"  {m:<16s} | run_ref={run_refs[m]} | MAE={ov['overall_mae']:.4f} | WAPE={wape_pct}")

    finally:
        cur.close()
        conn.close()
        mongo_client.close()

    return 0


if __name__ == "__main__":
    sys.exit(main())
