# Grocery Store Inventory Management and Analysis System

[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com)
[![MySQL 8.0](https://img.shields.io/badge/MySQL-8.0+-4479A1?logo=mysql&logoColor=white)](https://www.mysql.com/)
[![MongoDB](https://img.shields.io/badge/MongoDB-Community-47A248?logo=mongodb&logoColor=white)](https://www.mongodb.com/)
[![scikit-learn](https://img.shields.io/badge/scikit--learn-1.6+-F7931E?logo=scikitlearn&logoColor=white)](https://scikit-learn.org/)

An enterprise-grade, perishable-aware grocery supply chain management and replenishment system. The platform combines a **3NF MySQL 8.0** transactional core enforcing database-level business invariants, a **MongoDB** document store for high-frequency external market price feeds and audit trails, and a **closed-loop machine learning replenishment engine** (`GradientBoostingRegressor`) that generates automated, safety-stock-adjusted purchase orders directly into the database.

**Key Documentation & Artifacts:** [System Design (`docs/SYSTEM_DESIGN.md`)](docs/SYSTEM_DESIGN.md) &bull; [Indexing & EXPLAIN Report (`docs/explain_report.md`)](docs/explain_report.md) &bull; [Backtest Results JSON (`docs/backtest_results.json`)](docs/backtest_results.json) &bull; [Database Schema (`db/schema.sql`)](db/schema.sql)

---

## Key Capabilities

- **Strict First-Expired, First-Out (FEFO) Allocation:** Point-of-Sale cursor procedure (`SellProduct`) splits billing across batches ordered by expiration date, backed by atomic `FOR UPDATE` batch-level lock checks that prevent overdrafts or sales of expired inventory.
- **Licence-Gated Procurement & Inbound Quality Grading:** Database triggers enforce food-safety compliance by blocking purchase orders to expired or suspended suppliers (`trg_po_license_check`), while goods receipt triggers automatically compute batch expiration from SKU shelf life and advance order statuses.
- **Automated Expiry Sweeps:** Scheduled database event (`ev_expire_batches`) sweeps expired inventory daily, recording categorized write-offs in `WastageLog` and bringing quantity balances to zero.
- **Closed-Loop ML Replenishment:** Eliminates disjointed spreadsheets by connecting demand predictions directly to transactional tables. An in-database procedure (`GenerateReorderSuggestions`) scales safety buffers dynamically based on 90-day ABC revenue classes and walk-forward prediction variance.
- **Atomic Two-Phase Purchase Approvals:** Stored procedure `ApproveSuggestion` allows store managers to review and transition replenishment suggestions into formal, confirmed purchase orders under row locks.
- **Operational Analytics & Wholesale Price Benchmarking:** Multi-dimensional views evaluate ABC–XYZ demand variability matrices (`ProductClassView`), product-level net profitability after wastage and supplier rejections (`ProductProfitView`), and supplier price competitiveness against daily Mandi/APMC wholesale benchmarks.

---

## System Architecture

```mermaid
flowchart TB
    subgraph Client["Presentation Layer (Zero-Build Vanilla JS)"]
        UI["Single-Page 4-Tab Dashboard\n(Billing FEFO, Procurement, AI Replenishment, Analytics & Audit)"]
    end

    subgraph Service["Application Services Layer (FastAPI & Python 3.11+)"]
        API["FastAPI REST Endpoints\n(/api/sales, /api/stock, /api/purchase-orders, /api/suggestions, /api/analytics)"]
        ML["ML Pipeline (scikit-learn)\nWalk-Forward GBM & Baseline Forecasting"]
        Sim["Discrete-Event Policy Backtester\n(Fixed ROP vs. Forecast ABC-Weighted)"]
    end

    subgraph Relational["Transactional Relational Engine (MySQL 8.0)"]
        direction TB
        Tables["11 Normalized Tables in 3NF\n(Supplier, Product, PurchaseOrder, StockBatch, Sale, ...)"]
        Logic["7 Triggers | 4 Stored Procedures | 2 Functions | 1 Event\n(trg_po_license_check, SellProduct, ExpireBatches, ...)"]
        Views["7 Analytical Views\n(DailyProductSalesView, ProductClassView, ProductProfitView, ...)"]
        Tables --- Logic
        Logic --- Views
    end

    subgraph Document["Document & Event Store (MongoDB)"]
        direction TB
        MP["market_prices\n(Daily wholesale mandi modal feeds)"]
        FR["forecast_runs\n(Model metadata, hyperparams, MAE/WAPE metrics)"]
        AL["audit_log\n(Append-only actor-tagged operational event trail)"]
    end

    UI <-->|HTTP / JSON| API
    API <-->|mysql-connector (explicit txn context)| Relational
    API <-->|pymongo| Document
    ML -->|Pulls 180d sales| Views
    ML -->|Pulls mandi wholesale prices| MP
    ML -->|Writes 14d predictions| Tables
    ML -->|Logs run metrics| FR
    API -->|Logs transactions| AL
```

### Hybrid SQL + NoSQL Design Rationale
- **MySQL 8.0 Core:** Structured transactional records requiring ACID guarantees, referential integrity, and concurrency control (orders, receipts, batch balances, sales, wastage) reside in MySQL. Database triggers and procedures guarantee that business rules (such as blocking expired supplier procurement or expired batch sales) cannot be bypassed by upstream application code.
- **MongoDB Core:** Semi-structured, high-volume, and time-series data reside in MongoDB:
  - `market_prices`: Captures variable commodity price feeds from external wholesale agricultural markets (APMC/Mandi).
  - `forecast_runs`: Stores JSON experiment parameters, feature importance arrays, and per-product error metrics across model iterations.
  - `audit_log`: High-throughput, append-only chronological log capturing every user and system mutation (`PO_CREATED`, `SALE_COMPLETED`, `BATCH_EXPIRED`, etc.).

---

## Database Schema & Relational Design

The schema implements **11 normalized tables in 3NF** with two intentional, trigger-maintained denormalizations.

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

### Schema Normalization & Integrity
1. **Third Normal Form (3NF):** Entities eliminate all partial and transitive dependencies. For example, `StockBatch` and `SaleItem` do not store redundant `product_id` or `supplier_id` attributes, as these are deterministically resolved via `PurchaseOrderItem -> PurchaseOrder`. Materialized and logical SQL views (`StockView`, `SaleDetailView`) provide flattened projections for reporting.
2. **Point-in-Time Historical Fact Integrity:** `SaleItem.unit_price` stores the exact transaction price at the time of purchase rather than joining dynamically to `Product.selling_price`, ensuring historical revenue records remain immutable under catalog updates.
3. **Controlled Trigger-Maintained Denormalizations:**
   - `PurchaseOrderItem.quantity_received`: Incrementally updated by `trg_batch_received` upon each delivery.
   - `StockBatch.quantity_remaining`: Initialized by `trg_batch_init` and decremented by `trg_saleitem_deduct` and `trg_wastage_deduct`.
   - *Design Justification:* Point-of-sale checkout line allocation and PO status queries sit on the hot transaction path. Maintaining atomic running balances avoids expensive full-table scans across historical `SaleItem` and `WastageLog` records.

### Database Programmability Objects
- **7 Triggers:** `trg_batch_init`, `trg_batch_received`, `trg_po_license_check`, `trg_saleitem_guard`, `trg_saleitem_deduct`, `trg_wastage_guard`, `trg_wastage_deduct`.
- **2 Deterministic Functions:** `usable_stock(product_id)` (returns total non-expired stock), `on_order_qty(product_id)` (returns pending order volume).
- **4 Stored Procedures:** `SellProduct` (FEFO cursor sales allocation), `GenerateReorderSuggestions` (ML replenishment calculations), `ApproveSuggestion` (atomic PO generation), `ExpireBatches` (batch expiry sweep).
- **1 Scheduled Event:** `ev_expire_batches` (`ON SCHEDULE EVERY 1 DAY`).
- **7 Views:** `SaleDetailView`, `StockView`, `DailyProductSalesView`, `SupplierScoreView`, `ForecastAccuracyView`, `ProductClassView`, `ProductProfitView`.
- **10 Secondary Indexes:** `idx_stockbatch_expiry_remaining`, `idx_stockbatch_po_item`, `idx_poi_product`, `idx_poi_po`, `idx_saleitem_batch`, `idx_saleitem_sale`, `idx_sale_sold_at`, `idx_forecast_product_date`, `idx_reorder_status`, `idx_wastage_batch`.
- **Role-Based Access Control (RBAC):** Native MySQL roles (`'OWNER'`, `'MANAGER'`, `'STAFF'`) applying the principle of least privilege.

---

## Dashboard UI (4 Operational & Analytical Tabs)

The zero-build dashboard (`frontend/index.html`, `frontend/app.js`, `frontend/styles.css`) connects directly to the FastAPI backend, displays live MySQL + MongoDB health status, tags mutations with the selected `Actor (Audit Log)` (`Manager`, `Staff`, or `Owner`), and exposes inline SQL / MongoDB query panels alongside live workflows:

1. **1. Billing (FEFO) & Inventory:** Multi-item FEFO POS checkout (`SellProduct()`), batch split receipt display, on-demand `Clear Expired Stock Now` (`ExpireBatches()`), manual `SPOILED`/`DAMAGED` wastage write-off form, **Near-Expiry Markdown Candidates** table, and searchable **Active Stock Batches** (`StockView`) with `Expires Today` / `1d left` / `2d left` alerts.
2. **2. Procurement & Receiving:** **Suppliers & Food-Safety Licences** compliance table (expired licences in red, `<30d` in amber), licence-gated **Create Purchase Order** (`trg_po_license_check`), **Goods Receipt & Quality Grading** (`A`/`B`/`C`, rejected qty, auto-expiry), and **Purchase Orders & Line Items** progress table.
3. **3. AI Replenishment & Approvals:** On-demand **Run ML Forecast Pipeline**, **Regenerate Reorder Suggestions** (`GenerateReorderSuggestions`), ABC safety-stock scaling legend (`2.0×`, `1.6×`, `1.0×`), and **Reorder Suggestions** queue with one-click **Approve** (`ApproveSuggestion` atomic PO creation) and **Reject** actions.
4. **4. Analytics & Audit:** Plain-English **Glossary & Abbreviations**, interactive **Forecast vs. Actuals** Chart.js curve (28d history + 14d horizon per SKU), **AI Ordering vs. Fixed Ordering** backtest comparison KPIs and charts, **Net Profit vs. Wastage & Rejects** chart + Class A Margin Leakage alerts, **ABC–XYZ Matrix**, **XYZ Wastage Breakdown**, **Supplier Scorecard & Mandi Price Benchmark** (`Price vs. Mandi`), and **MongoDB Audit Log (Latest 20 Actions)**.

---

## Core Workflows

### 1. FEFO Point-of-Sale Billing
When a customer checkout occurs:
1. The client sends product ID, requested quantity, and optional unit price to `POST /api/sales`.
2. Stored procedure `SellProduct` opens a cursor over `StockBatch` ordered by `expiry_date ASC, batch_id ASC`.
3. The cursor iterates across active batches, creating individual `SaleItem` records.
4. Before insertion, trigger `trg_saleitem_guard` locks each batch row (`FOR UPDATE`) and validates that the batch is unexpired and possesses sufficient remaining quantity.
5. Trigger `trg_saleitem_deduct` decrements `StockBatch.quantity_remaining`.
6. If the entire requested quantity cannot be fulfilled from non-expired stock, the procedure raises an exception (`SQLSTATE 45000: Insufficient stock`), cleanly rolling back the transaction and returning HTTP 400 JSON.

### 2. Licence-Gated Procurement & Quality Receiving
1. When a purchase order is submitted (`POST /api/purchase-orders`), trigger `trg_po_license_check` checks the vendor's record in `Supplier`. If `license_valid_until < CURDATE()` or `status = 'SUSPENDED'`, the insert is blocked with `SQLSTATE 45000` (returned as HTTP 400).
2. Upon delivery, the receiving supervisor inspects goods and records accepted volume, rejected volume, and assigned quality grade (`A`, `B`, or `C`) via `POST /api/receipts`.
3. Trigger `trg_batch_init` automatically assigns `expiry_date = received_on + shelf_life_days` (if not provided) and initializes `quantity_remaining = quantity_received`.
4. Trigger `trg_batch_received` increments `PurchaseOrderItem.quantity_received` and transitions the parent PO status to `PARTIALLY_RECEIVED` or `RECEIVED`.

### 3. Automated Expiry Maintenance
1. Scheduled event `ev_expire_batches` triggers daily (`ON SCHEDULE EVERY 1 DAY`) to execute `ExpireBatches()` (and can be triggered on demand via `POST /api/wastage/expire-now`).
2. The procedure scans all batches where `expiry_date < CURDATE() AND quantity_remaining > 0`.
3. For every expired batch, it writes an entry into `WastageLog` with `reason = 'EXPIRED'`.
4. Trigger `trg_wastage_deduct` decrements `StockBatch.quantity_remaining` to zero, instantly removing expired stock from active POS visibility.

### 4. ML Replenishment Approval
1. The forecast engine predicts demand for the next 14 days and persists predictions into `DemandForecast`.
2. Procedure `GenerateReorderSuggestions` evaluates stock levels:
   $$\text{cover\_days} = \min(\text{lead\_time} + \text{review\_days}, \text{shelf\_life})$$
   $$\text{safety\_stock} = \text{service\_factor} \times \text{MAE} \times \sqrt{\text{cover\_days}}$$
   $$\text{reorder\_need} = \text{forecast\_demand} + \text{safety\_stock} - \text{usable\_stock} - \text{on\_order\_qty}$$
   where $\text{service\_factor}$ dynamically scales by ABC revenue class ($2.0$ for Class A, $1.6$ for Class B, $1.0$ for Class C).
3. Quantities are rounded up to the vendor's Minimum Order Quantity (MOQ) and queued in `ReorderSuggestion`.
4. Store managers review proposed orders on the dashboard and trigger `POST /api/suggestions/{suggestion_id}/approve`, which executes `ApproveSuggestion` to generate a confirmed purchase order atomically.

### 5. Operational Analytics & Compliance Monitoring
- **Baseline Comparison Audit:** Tracks products where the gradient boosting model outperforms or lags the seasonal-naive baseline to maintain visibility on forecasting reliability.
- **Near-Expiry Clearance Alerts:** Queries batches within 48 hours of expiration whose remaining stock exceeds predicted demand through expiry, identifying items that require immediate promotional markdowns.
- **Class A Margin Leakage Audit:** Identifies high-revenue items (Class A) whose net profit margin falls below the store average due to excessive spoilage or supplier rejections.
- **Demand Variability Wastage Breakdown:** Aggregates wastage cost across XYZ demand variability tiers to verify whether volatile demand profiles drive disproportionate inventory loss.

---

## Forecasting & Policy Backtest Results

The machine learning pipeline evaluates three candidate model architectures on a strict, walk-forward 28-day held-out test window (`ml/forecast_pipeline.py`):
1. `seasonal_naive`: Weekly lag baseline ($y_{t-7}$).
2. `moving_average`: 7-day rolling window mean.
3. `gbm`: `GradientBoostingRegressor` trained on calendar features, autoregressive lags ($t-1, t-7, t-14$), rolling statistics, catalog retail prices, and wholesale Mandi modal prices.

### Empirical 28-Day Simulation Comparison
A discrete-event inventory backtest simulator (`ml/backtest_experiment.py`) replayed 28 days of held-out store operations (`2026-11-06` to `2026-12-03`) across all 20 SKUs, comparing a standard **Fixed Reorder-Level Policy (Fixed ROP)** against the **Forecast-Driven ABC-Weighted Policy**.

The empirical results from [`docs/backtest_results.json`](docs/backtest_results.json) show substantial spoilage-volume and stock-out reductions:

| Metric | Fixed Reorder Policy | Forecast-Driven ABC Policy | Absolute Delta | Relative Change |
|---|---:|---:|---:|---:|
| **Total Spoilage Quantity** | 447.5 units | 318.0 units | **-129.5 units** | **-28.94%** |
| **Total Wastage Cost (INR)** | ₹7,164.83 | ₹8,625.60 | +₹1,460.77 | +20.39% |
| **Store-Wide Stock-Out Days** | 10 days | 1 day | **-9 days** | **-90.00%** |
| **Unmet Customer Demand** | 56.5 units | 1.5 units | **-55.0 units** | **-97.35%** |
| **Average Daily Stock Held** | 803.04 units | 812.30 units | +9.26 units | +1.15% |
| **Total Replenishment Orders** | 156 orders | 404 orders | +248 orders | +159.0% (smaller, frequent cycles) |

#### Key Operational Insights
- **Spoilage Collapse in Fast-Moving Leafy Greens:** Rapidly spoiling items achieved dramatic wastage reductions without stock-outs. Coriander (2-day shelf life) wastage fell from **299.0 bunches to 100.0 bunches (-66.6%)**.
- **Near-Perfect Service Reliability:** Mean per-SKU service level across all 20 products improved from **97.97% to 99.89%** while cutting unmet customer demand by **97.35%** (total stock-out days down from 10 to 1) with nearly identical average daily stock (+1.15% due to `2.0×` Class A safety buffers on high-value SKUs).
- **Frequent Right-Sized Batches:** The model achieved these availability and unit-spoilage gains by shifting procurement from infrequent, bulky orders to dynamic, MOQ-aligned deliveries synchronized with predicted demand windows.

---

## Query Indexing & Performance Benchmarks

To ensure sub-millisecond latencies on checkout transactions and fast analytical rollups, ten secondary indexes were profiled using `EXPLAIN` and `EXPLAIN ANALYZE` against an unindexed baseline schema (`docs/explain_report.md`):

1. **Elimination of Full Table Scans on High-Volume Sales:**
   - In 90-day sales aggregations (`ProductClassView`), the unindexed engine performed a full table scan (`type = ALL`) across all 13,454 rows of `SaleItem` (`cost = 15,522`).
   - With secondary indexes, MySQL performs an index range scan on `Sale.sold_at` (`idx_sale_sold_at`) driving indexed lookups into `SaleItem` (`idx_saleitem_sale`), reducing query cost to `cost = 7,294` (**53.0% cost reduction**).
2. **Hot-Path FEFO Batch Allocation Optimization (`SellProduct`):**
   - The cursor query selecting candidate batches for Tomato (`product_id = 4`) previously performed a full table scan and filesort across `StockBatch` (`cost = 313`, latency `0.288 ms`).
   - Applying composite index `idx_stockbatch_expiry_remaining (expiry_date, quantity_remaining)` enabled an index range scan with condition pushdown (`cost = 37`, latency `0.0573 ms`), delivering an **8.5x cost reduction** and **~5.0x latency improvement**, critically minimizing row lock contention under concurrent checkouts.

For detailed query execution trees, cost comparisons, and architecture specifications, refer to:
- 📄 **[MySQL Indexing & EXPLAIN Benchmark Report](docs/explain_report.md)**
- 📄 **[System Architecture & Technical Design Document](docs/SYSTEM_DESIGN.md)**

---

## Tech Stack

| Component | Technology | Rationale |
|---|---|---|
| **Relational DBMS** | MySQL 8.0+ | ACID transactions, triggers, procedures, functions, window functions, RBAC |
| **Document Store** | MongoDB Community 7.0+ | Time-series Mandi feeds, model experiment run metadata, append-only audit trail |
| **Backend API** | Python 3.11+, FastAPI, Uvicorn | High-performance API, Pydantic validation, context-managed DB transactions |
| **ML & Analytics** | scikit-learn, pandas, numpy | Gradient Boosting, time-series lag feature extraction, policy backtesting |
| **Frontend UI** | HTML5, Modern CSS, Vanilla JS, Chart.js v4 | Clean single-page dashboard with zero build-step or bundler dependencies |
| **Testing & Simulation** | pytest, FastAPI TestClient, Faker | Full coverage for API routes, database triggers, procedures, and data generation |

---

## Local Setup & Usage

### Prerequisites
- **Python 3.11+**
- **MySQL Server 8.0+** running on `localhost:3306`
- **MongoDB Community Server** running on `localhost:27017`
- **Node.js** (optional, for frontend static syntax verification)

### 1. Clone & Environment Configuration
```bash
git clone https://github.com/JainaavPramod/grocery-inventory-dbms.git
cd grocery-inventory-dbms

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Create a local environment file from the provided template:
```bash
cp .env.example .env
```
Default configuration values in `.env` (matching `.env.example`):
```ini
MYSQL_HOST=localhost
MYSQL_USER=root
MYSQL_PASSWORD=
MYSQL_DB=grocery_db
MONGO_URI=mongodb://localhost:27017
MONGO_DB=grocery_nosql
```

### 2. Initialize Database, Seed History & Train Models
Execute the end-to-end data generation, model training, and policy backtest pipeline:
```bash
# 1. Apply schema and simulate 180 days of store operations + Mandi market feeds
python scripts/seed_data.py

# 2. Run the ML walk-forward training pipeline and store forecasts
python ml/forecast_pipeline.py

# 3. Execute the 28-day held-out policy simulation
python ml/backtest_experiment.py
```

### 3. Launch the Application Service
Start the FastAPI server:
```bash
uvicorn backend.main:app --reload --port 8000
```
- **Web Dashboard:** [http://localhost:8000](http://localhost:8000)
- **Interactive OpenAPI Documentation:** [http://localhost:8000/docs](http://localhost:8000/docs)
- **ReDoc API Explorer:** [http://localhost:8000/redoc](http://localhost:8000/redoc)

### 4. Run the Test Suite
Run automated unit, integration, and database invariant tests:
```bash
pytest -v
```

---

## Core API Endpoints

### Health & Master Data
- `GET /api/health`: Verify live MySQL and MongoDB connectivity.
- `GET /api/products`: List products with `usable_stock`, `on_order_qty`, and 90-day ABC–XYZ class.

### Point of Sale & Inventory
- `POST /api/sales`: Process an atomic multi-line customer checkout via FEFO cursor allocation (`SellProduct`).
- `GET /api/sales/recent`: Return recent sales with line-item batch allocations (`SaleDetailView`).
- `GET /api/stock`: List active inventory batches sorted in FEFO order (`StockView`).
- `POST /api/wastage`: Record manual `SPOILED` or `DAMAGED` write-offs (`trg_wastage_guard`).
- `POST /api/wastage/expire-now`: Trigger batch expiry sweep procedure on demand (`ExpireBatches`).

### Procurement & Quality Ingestion
- `GET /api/suppliers`: Retrieve vendor registry with compliance status and licence validity flags.
- `GET /api/suppliers/{supplier_id}/products`: List products, agreed prices, and MOQs offered by a supplier.
- `GET /api/purchase-orders`: List purchase order headers and line items.
- `POST /api/purchase-orders`: Create a new purchase order (`trg_po_license_check`).
- `POST /api/receipts`: Record delivery, assign quality grades (`A`/`B`/`C`), log rejected quantities, and initialize batch.

### ML Replenishment & Decision Approval
- `GET /api/suggestions`: Retrieve generated replenishment proposals with safety stock and coverage metrics.
- `POST /api/suggestions/generate`: Recompute reorder suggestions via procedure `GenerateReorderSuggestions`.
- `POST /api/suggestions/{suggestion_id}/approve`: Atomically approve a pending suggestion into a confirmed purchase order (`ApproveSuggestion`).
- `POST /api/suggestions/{suggestion_id}/reject`: Reject a pending reorder suggestion.
- `POST /api/forecast/run`: Trigger on-demand walk-forward forecast model training (`ml/forecast_pipeline.py`).

### Operational Analytics & Benchmarks
- `GET /api/analytics/supplier-scorecard`: Cross-database join of supplier reliability against Mandi wholesale modal benchmarks.
- `GET /api/analytics/abc-xyz`: 90-day ABC revenue share and XYZ demand variability classification matrix (`ProductClassView`).
- `GET /api/analytics/profitability`: Product-level revenue, COGS, wastage cost, and net profit margins (`ProductProfitView`).
- `GET /api/analytics/forecast-accuracy`: Model MAE/WAPE error comparisons between Gradient Boosting and baseline models.
- `GET /api/analytics/forecast-series/{product_id}`: Daily actuals plus GBM & seasonal-naive predictions (28d past + 14d future) for Chart.js.
- `GET /api/analytics/markdown-candidates`: Identify batches expiring within 48 hours holding surplus inventory above predicted sales.
- `GET /api/analytics/backtest`: Serve `docs/backtest_results.json`.
- `GET /api/audit-log`: Retrieve chronological actor-tagged operational event history from MongoDB `audit_log` (default latest 20 entries).

---

## Project Structure

```text
grocery-inventory-dbms/
├── backend/
│   ├── __init__.py
│   ├── db.py                    # MySQL & MongoDB connection helpers, JSON serializer & audit logger
│   └── main.py                  # FastAPI REST routes, error handlers & static UI mounting
├── db/
│   └── schema.sql               # 11 3NF tables, 7 triggers, 4 procedures, 2 functions, 1 event, 7 views
├── docs/
│   ├── er_diagram.png           # Entity-Relationship Diagram (high-resolution)
│   ├── er_mapping.png           # ER-to-Relational Schema Mapping
│   ├── dfd_level0.png           # Level 0 DFD — Context Diagram
│   ├── dfd_level1.png           # Level 1 DFD
│   ├── dfd_level2.png           # Level 2 DFD — Detailed Decomposition
│   ├── backtest_results.json    # 28-day empirical policy backtest simulation data
│   ├── explain_report.md        # Before/after MySQL EXPLAIN & EXPLAIN ANALYZE indexing benchmark
│   └── SYSTEM_DESIGN.md         # Comprehensive system architecture & technical specification
├── frontend/
│   ├── app.js                   # Client-side state manager, API bridge & Chart.js rendering
│   ├── index.html               # Semantic HTML5 single-page operational dashboard
│   └── styles.css               # Responsive design, status badges, and data tables
├── ml/
│   ├── backtest_experiment.py   # Discrete-event inventory policy simulation engine
│   └── forecast_pipeline.py     # Walk-forward Gradient Boosting & baseline forecasting engine
├── scripts/
│   ├── benchmark_explain.py     # Automated EXPLAIN / EXPLAIN ANALYZE report generator
│   ├── generate_diagrams.py     # Generates high-resolution ER diagram & relational mapping PNGs
│   ├── generate_dfd.py          # Generates Level 0–2 Data Flow Diagram PNGs
│   └── seed_data.py             # 180-day chronological store simulator & Mandi market feeds
├── tests/
│   ├── conftest.py              # Test fixtures and database configuration
│   ├── test_api.py              # FastAPI endpoint integration & database trigger tests
│   └── test_db_objects.py       # Direct MySQL procedure, function, trigger & view assertions
├── .env.example                 # Environment configuration template
├── .gitignore
└── requirements.txt             # Python dependencies
```

---

## System Diagrams

Print-ready, high-resolution diagrams exported from the design pipeline ([`scripts/generate_diagrams.py`](scripts/generate_diagrams.py), [`scripts/generate_dfd.py`](scripts/generate_dfd.py)):
- [Entity-Relationship Diagram (`docs/er_diagram.png`)](docs/er_diagram.png)
- [ER-to-Relational Schema Mapping (`docs/er_mapping.png`)](docs/er_mapping.png)
- [Level 0 DFD (`docs/dfd_level0.png`)](docs/dfd_level0.png) &bull; [Level 1 DFD (`docs/dfd_level1.png`)](docs/dfd_level1.png) &bull; [Level 2 DFD (`docs/dfd_level2.png`)](docs/dfd_level2.png)

### Entity-Relationship Diagram
![ER Diagram](docs/er_diagram.png)

### ER-to-Relational Schema Mapping
![ER Mapping](docs/er_mapping.png)

### Data Flow Diagrams

| Level | Diagram | Description |
|---|---|---|
| **Level 0** | ![DFD Level 0](docs/dfd_level0.png) | Context Diagram — system boundary and external entities |
| **Level 1** | ![DFD Level 1](docs/dfd_level1.png) | Major subsystem processes and primary data stores |
| **Level 2** | ![DFD Level 2](docs/dfd_level2.png) | Detailed decomposition of core processing flows |
