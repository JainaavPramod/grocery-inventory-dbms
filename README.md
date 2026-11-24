# AI-Driven Grocery Inventory Management & Analysis System

A perishable-aware grocery supply chain DBMS project built for the **Database Management Systems (DBMS) Laboratory**. It combines a **3NF MySQL 8** transactional core (with triggers, stored procedures, functions, views, scheduled events, window functions, and roles), a **MongoDB** NoSQL store (`market_prices`, `forecast_runs`, `audit_log`), a **scikit-learn** closed-loop demand forecasting & policy backtest pipeline, a **FastAPI** backend, and a **plain HTML/CSS/JS + Chart.js** single-page dashboard.

---

## Tech Stack

| Layer | Technology |
|---|---|
| **Relational DBMS** | MySQL 8.0+ (triggers, stored procedures, functions, views, `EVENT` scheduler, `CREATE ROLE` / `GRANT`, 10 secondary indexes) |
| **NoSQL Store** | MongoDB Community (`pymongo`) — `market_prices`, `forecast_runs`, `audit_log` |
| **Backend API** | Python, FastAPI, Uvicorn, `mysql-connector-python`, Pydantic |
| **ML & Analytics** | `scikit-learn` (`GradientBoostingRegressor`), `pandas`, `numpy` |
| **Frontend Dashboard** | Plain HTML5, CSS3, Vanilla JavaScript, Chart.js v4 (CDN) — zero build step |
| **Data Generation & Testing** | `Faker`, `pytest` (DB object tests + FastAPI `TestClient` integration tests) |

---

## Architecture Overview: SQL + NoSQL & Closed-Loop AI

Rather than treating ML as an isolated prediction script, this system closes the loop directly inside the database:

1. **Multi-Store Feature Ingestion:** `ml/forecast_pipeline.py` pulls 180 days of daily sales per product from MySQL `DailyProductSalesView` (zero-filling missing days so intermittent slow movers are modeled honestly) and joins wholesale modal prices from MongoDB `market_prices`.
2. **Walk-Forward Validation:** Evaluates `seasonal_naive`, `moving_average`, and `GradientBoostingRegressor` (`gbm`) on a strict, non-shuffled 28-day held-out window before `CURDATE()`, then writes predictions to MySQL `DemandForecast` and training metadata/per-product MAE & WAPE to MongoDB `forecast_runs` (linked via `DemandForecast.run_ref`).
3. **In-Database Replenishment (`GenerateReorderSuggestions`):** A MySQL stored procedure reads `DemandForecast`, `ForecastAccuracyView`, `ProductClassView` (ABC–XYZ window-function view), `SupplierScoreView`, `usable_stock()`, and `on_order_qty()` to compute MOQ-rounded reorder quantities:
   - `cover_days = LEAST(lead_time_days + review_days, shelf_life_days)`
   - `safety_stock = service_factor * MAE * SQRT(cover_days)` where `service_factor` is `2.0` (Class A, ~95% SL), `1.6` (Class B, ~90% SL), or `1.0` (Class C, ~80% SL)
   - `need = demand_cover + safety_stock - usable_stock - on_order_qty`
4. **Atomic Human Approval (`ApproveSuggestion`):** A manager reviews `PENDING` rows in `ReorderSuggestion` and approves them inside an atomic MySQL transaction (`FOR UPDATE` row lock), creating a `PurchaseOrder` + `PurchaseOrderItem` (still guarded by `trg_po_license_check`).
5. **Cross-Store Supplier Benchmark & Audit Trail:**
   - `/api/analytics/supplier-scorecard` joins MySQL `SupplierScoreView` (`effective_cost`, quality, rejection, on-time rate) with MongoDB `market_prices` to compute `% vs. Mandi Modal Price`.
   - Every write operation (`SALE_COMPLETED`, `PO_CREATED`, `BATCH_RECEIVED`, `WASTAGE_LOGGED`, `BATCH_EXPIRED`, `SUGGESTION_APPROVED`, `SUGGESTION_REJECTED`) records the selected actor in MongoDB `audit_log`.

---

## ER Diagram & 3NF Relational Schema (`db/schema.sql`)

```mermaid
erDiagram
    SUPPLIER ||--o{ SUPPLIERPRODUCT : offers
    PRODUCT ||--o{ SUPPLIERPRODUCT : "offered as"
    SUPPLIER ||--o{ PURCHASEORDER : receives
    PURCHASEORDER ||--o{ PURCHASEORDERITEM : contains
    PRODUCT ||--o{ PURCHASEORDERITEM : "ordered in"
    PURCHASEORDERITEM ||--o{ STOCKBATCH : "delivered as"
    SALE ||--o{ SALEITEM : contains
    STOCKBATCH ||--o{ SALEITEM : "sold from"
    STOCKBATCH ||--o{ WASTAGELOG : "written off in"
    PRODUCT ||--o{ DEMANDFORECAST : forecasted
    PRODUCT ||--o{ REORDERSUGGESTION : "suggested for"
    SUPPLIER ||--o{ REORDERSUGGESTION : "proposed from"
    REORDERSUGGESTION |o--o| PURCHASEORDER : becomes
```

### 11-Table 3NF Design & Normalization Notes

1. **`Supplier`**, **`Product`**, **`SupplierProduct`** (composite PK `(supplier_id, product_id)` — demonstrates 2NF via `agreed_price` and `min_order_qty` depending on the full composite key).
2. **`PurchaseOrder`**, **`PurchaseOrderItem`**, **`StockBatch`** (does *not* store `product_id` or `supplier_id` to avoid transitive dependency; flattened in `StockView`).
3. **`Sale`**, **`SaleItem`** (`unit_price` preserves historical price at time of sale, not redundancy), **`WastageLog`**.
4. **`DemandForecast`**, **`ReorderSuggestion`**.

- **Two Deliberate Trigger-Maintained Denormalizations:**
  - `PurchaseOrderItem.quantity_received` (updated by `trg_batch_received` on `StockBatch` insert; includes both accepted and rejected quantities).
  - `StockBatch.quantity_remaining` (initialized by `trg_batch_init` and decremented by `trg_saleitem_deduct` and `trg_wastage_deduct`).
  - Reason: hot-path FEFO billing and PO receipt status checks need these values on every read without scanning full `SaleItem` and `WastageLog` history.
- **SQL Objects Implemented:**
  - **7 Triggers:** `trg_batch_init`, `trg_batch_received`, `trg_po_license_check`, `trg_saleitem_guard`, `trg_saleitem_deduct`, `trg_wastage_guard`, `trg_wastage_deduct`
  - **2 Functions:** `usable_stock(product_id)`, `on_order_qty(product_id)`
  - **4 Stored Procedures:** `SellProduct`, `GenerateReorderSuggestions`, `ApproveSuggestion`, `ExpireBatches`
  - **1 Scheduled Event:** `ev_expire_batches` (`ON SCHEDULE EVERY 1 DAY`)
  - **7 Views:** `SaleDetailView`, `StockView`, `DailyProductSalesView`, `SupplierScoreView`, `ForecastAccuracyView`, `ProductClassView`, `ProductProfitView`
  - **3 MySQL Roles:** `OWNER`, `MANAGER`, `STAFF` with least-privilege `GRANT` statements

---

## Setup & Run Instructions

### Prerequisites
- **Python 3.11+** (tested with virtual environment `.venv`)
- **MySQL 8.0+** running locally on `localhost:3306`
- **MongoDB Community Server** running locally on `localhost:27017`

### 1. Clone & Create Virtual Environment
```bash
git clone https://github.com/JainaavPramod/grocery-inventory-dbms.git
cd grocery-inventory-dbms

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Configure Environment Variables
Copy `.env.example` to `.env` and adjust credentials if your local MySQL or MongoDB uses non-default settings:
```bash
cp .env.example .env
```
Default `.env` values:
```ini
MYSQL_HOST=localhost
MYSQL_USER=root
MYSQL_PASSWORD=
MYSQL_DB=grocery_db
MONGO_URI=mongodb://localhost:27017
MONGO_DB=grocery_nosql
```

### 3. Initialize Schema, Seed Data, and Run ML Pipelines
You can load the schema manually first if inspecting MySQL directly:
```bash
mysql -u root < db/schema.sql
```
Then run the chronological 180-day simulator (which also applies `db/schema.sql`, seeds 20 products, 6 suppliers, 210 days of MongoDB `market_prices`, FEFO sales, receipts, and wastage), followed by the ML forecasting pipeline and the 28-day policy backtest experiment:
```bash
python scripts/seed_data.py
python ml/forecast_pipeline.py
python ml/backtest_experiment.py
```

### 4. Start the FastAPI Backend & Dashboard
```bash
uvicorn backend.main:app --reload
```
- **Dashboard UI:** [http://localhost:8000](http://localhost:8000)
- **Interactive Swagger / OpenAPI Docs:** [http://localhost:8000/docs](http://localhost:8000/docs)

### 5. Run Automated Tests (Optional Verification)
```bash
pytest
```

---

## Viva Demo Walkthrough

Use the 4-tab dashboard at `http://localhost:8000` (with the **Actor** dropdown in the top header) to demonstrate every requirement from the DBMS Lab evaluation:

1. **FEFO Multi-Batch Sale (Tab 1 — Billing & Inventory):**
   - Check the **Active Stock Batches** table (sorted by `expiry_date ASC`) to locate a product with two active batches (e.g., an earlier-expiring batch with small remaining stock and a newer batch).
   - In **POS Billing**, sell a quantity larger than the first batch's `quantity_remaining` and click **Complete Sale (FEFO)**.
   - The **FEFO Sale Receipt** box shows the exact split across both `batch_id`s and expiry dates. Selling more than total usable stock cleanly surfaces MySQL `SQLSTATE 45000` (`Insufficient stock`).
2. **Expired-Licence Trigger Block (Tab 2 — Procurement & Receiving):**
   - In the **Suppliers** table, point out the expired-licence supplier (highlighted in red) and the supplier expiring within 30 days (highlighted in amber).
   - In **Create Purchase Order**, select the expired-licence supplier and submit. MySQL trigger `trg_po_license_check` aborts the `INSERT` with `SQLSTATE 45000` (`Supplier licence expired or supplier suspended`), displayed in a red banner.
   - Then create a PO for an `ACTIVE` supplier and record a delivery in **Goods Receipt & Quality Grading** (with Grade `A`/`B`/`C` and rejected qty) to show `trg_batch_init` computing expiry and `trg_batch_received` updating PO status (`PARTIALLY_RECEIVED` &rarr; `RECEIVED`).
3. **Nightly Expiry Write-Off & Markdown Candidates (Tab 1):**
   - Review the **Near-Expiry Markdown Candidates** panel (Sample Query 4) and click **Run Nightly Expiry Job Now** (`CALL ExpireBatches()`), or log a manual `SPOILED` / `DAMAGED` write-off (`trg_wastage_guard` prevents over-deduction).
4. **AI Replenishment & ABC-Weighted Approval (Tab 3 — AI Replenishment & Approvals):**
   - Click **Run ML Forecast Pipeline** or **Regenerate Reorder Suggestions** (`CALL GenerateReorderSuggestions('gbm', 2)`).
   - Point out how **Class A** (`2.0x`), **Class B** (`1.6x`), and **Class C** (`1.0x`) scale safety stock and MOQ rounding.
   - Click **Approve** on a `PENDING` suggestion to execute `ApproveSuggestion` atomically, creating a `SENT` Purchase Order and linking `po_id`.
5. **Forecast Accuracy, Policy Backtest & Margin Insights (Tab 4 — Analytics & Audit):**
   - **Forecast vs. Actuals:** Switch products in the dropdown to inspect 28 days of actuals vs. `gbm` and `seasonal_naive` + 14-day future forecast, plus **Sample Query 3** (products where `gbm` does not beat `seasonal_naive`).
   - **Policy Backtest Comparison:** Inspect KPI cards and charts comparing Fixed Reorder-Level vs. Forecast-Driven ABC-Weighted policies across wastage qty/cost, stock-out days, and average daily stock.
   - **Net Profit vs. Wastage:** Inspect **Sample Query 7** highlighting Class A products whose net margin falls below the store average due to wastage and rejected goods.
   - **ABC–XYZ Matrix & Sample Query 6:** Inspect the 3&times;3 grid and wastage % of revenue by XYZ variability class.
   - **Supplier Scorecard & Mandi Benchmark:** Inspect the MySQL + MongoDB cross-store join comparing `effective_cost` against MongoDB `market_prices`.
   - **MongoDB Audit Log:** Inspect the latest 50 actor-tagged events recorded during the demo.

---

## Repository Structure

```text
grocery-inventory-dbms/
├── backend/
│   ├── __init__.py
│   ├── db.py                    # MySQL connection pool, MongoDB client & audit logger
│   └── main.py                  # FastAPI REST API + static frontend hosting
├── db/
│   └── schema.sql               # 11 tables, 7 triggers, 2 functions, 4 procedures, 1 event, 7 views, 10 indexes, 3 roles
├── docs/
│   ├── backtest_results.json    # 28-day held-out policy backtest comparison output
│   └── explain_report.md        # Before/after MySQL EXPLAIN & EXPLAIN ANALYZE indexing report
├── frontend/
│   ├── index.html               # Single-page 4-tab dashboard
│   ├── styles.css               # Responsive layout, sticky tables, status badges
│   └── app.js                   # Vanilla JS API client & Chart.js visualizations
├── ml/
│   ├── forecast_pipeline.py     # Walk-forward GBM & baseline forecasting -> DemandForecast + MongoDB
│   └── backtest_experiment.py   # Fixed-ROP vs. Forecast ABC-weighted 28-day policy replay
├── scripts/
│   ├── benchmark_explain.py     # Automated EXPLAIN / EXPLAIN ANALYZE report generator
│   └── seed_data.py             # 180-day chronological store simulator & MongoDB market_prices seeder
├── tests/
│   ├── conftest.py
│   ├── test_api.py              # FastAPI TestClient endpoint, trigger & static route tests
│   └── test_db_objects.py       # MySQL trigger, procedure, function & view tests
├── .env.example                 # Environment variable template
├── .gitignore
├── PROJECT_SPEC.md              # Full project specification & design rationale
└── requirements.txt
```

### Reports
- **Indexing & Query Plan Report:** [`docs/explain_report.md`](docs/explain_report.md)
- **Policy Backtest JSON Output:** [`docs/backtest_results.json`](docs/backtest_results.json)
