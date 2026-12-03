# System Architecture & Technical Design Document
## Grocery Store Inventory Management and Analysis System

---

## 1. System Overview & Problem Context

Perishable retail inventory management (fresh fruits, vegetables, dairy, leafy greens) presents a difficult operational challenge: balancing product availability against rapid stock spoilage. Standard Enterprise Resource Planning (ERP) and inventory management systems typically rely on static reorder points (Fixed ROP / Min-Max policies) or disconnected machine learning pipelines that output predictions into offline reporting spreadsheets.

This architecture addresses the failure modes of decoupled systems:
1. **Disconnected Forecasting:** Prediction models operate outside the transactional engine, creating synchronization lags and human transcription delays that lead to either spoilage from over-procurement or stock-outs from under-procurement.
2. **Ignored Expiry Dynamics:** Traditional First-In, First-Out (FIFO) models allocate inventory based on arrival date rather than physical expiration dates, causing older stock with shorter shelf life to spoil on retail shelves.
3. **Unenforced Compliance Guardrails:** Food-safety regulatory compliance (such as vendor food licensing validity) and inventory deduction consistency are often deferred to application code rather than guaranteed as database-level invariants.

To solve these challenges, this system implements a **hybrid relational and document architecture**:
- **Transactional Core (MySQL 8.0):** Enforces 3NF relational integrity, concurrency-safe First-Expired, First-Out (FEFO) stock allocation via row-level locking, automated expiry write-offs, licence-gated procurement triggers, and stored procedures for demand replenishment calculations.
- **Analytical & Document Store (MongoDB):** Ingests high-frequency semi-structured wholesale market feeds (Mandi modal prices), captures comprehensive walk-forward forecast experiment metadata, and maintains an append-only operational audit log.
- **Closed-Loop Replenishment Pipeline:** A walk-forward Machine Learning forecasting engine (`scikit-learn` Gradient Boosting) directly interacts with database views. An in-database replenishment stored procedure consumes forecasts, dynamically scales safety stock using ABC classification service factors, and generates proposed purchase orders for managerial sign-off.

---

## 2. Core Operational Workflows

The platform models five end-to-end grocery supply chain workflows:

```mermaid
flowchart TD
    subgraph Procurement["1. Procurement & Quality Ingestion"]
        A[Check Supplier Licence] -->|Valid| B[Issue Purchase Order]
        A -->|Expired / Suspended| X[Abort via Trigger]
        B --> C[Receive Delivery]
        C --> D[Grade Quality A/B/C & Log Rejections]
        D --> E[Initialize StockBatch with Expiry Date]
    end

    subgraph InventoryPOS["2. POS Billing & Inventory Depletion"]
        F[POS Sale Initiated] --> G[FEFO Cursor Allocation]
        G --> H[Check Batch Expiry & Stock Guard]
        H -->|Valid| I[Deduct quantity_remaining]
        H -->|Expired / Short| Y[Rollback Transaction]
    end

    subgraph ExpiryMaintenance["3. Automated Expiry Maintenance"]
        J[Daily Expiry Event / Job] --> K[Scan Expired Batches]
        K --> L[Insert WastageLog with Reason EXPIRED]
        L --> M[Deduct Remaining Quantity to Zero]
    end

    subgraph ReplenishmentLoop["4. Closed-Loop AI Replenishment"]
        N[Ingest Daily Sales & Mandi Prices] --> O[Walk-Forward Gradient Boosting]
        O --> P[Store Predictions in DemandForecast]
        P --> Q[Execute GenerateReorderSuggestions]
        Q --> R[Scale Safety Stock by ABC Class]
        R --> S[Atomic Managerial Approval into PO]
    end

    E -.-> G
    I -.-> N
    M -.-> N
    S -.-> A
```

### 2.1 FEFO POS Billing & Concurrency Control
Sales lines are processed against `StockBatch` using a strict First-Expired, First-Out cursor (`SellProduct`). When a checkout request arrives:
- The procedure scans active batches (`expiry_date >= CURDATE() AND quantity_remaining > 0`) ordered by `expiry_date ASC, batch_id ASC`.
- Units are allocated across earliest-expiring batches until the requested volume is fulfilled.
- If a sale spans multiple batches (e.g., purchasing 12 kg when the oldest batch only holds 4 kg), multiple `SaleItem` rows are recorded under a single `sale_id`.
- Before insertion, `trg_saleitem_guard` locks the target batch row (`FOR UPDATE`) and validates that the batch is neither expired nor overdrawn. `trg_saleitem_deduct` decrements `StockBatch.quantity_remaining`.
- If aggregate usable stock is insufficient, the transaction rolls back cleanly with `SQLSTATE 45000`.

### 2.2 Licence-Gated Procurement & Quality Receiving
- **Procurement Gate:** `trg_po_license_check` runs before any `PurchaseOrder` insertion. If the supplier's food-safety licence is expired (`license_valid_until < CURDATE()`) or account status is `SUSPENDED`, the insert is aborted with `SQLSTATE 45000`.
- **Quality Receiving:** When goods arrive, physical stock is graded (`A`, `B`, `C`) and inspected for rejections.
- **Batch Initialization:** `trg_batch_init` computes `expiry_date = received_on + shelf_life_days` (if not explicitly specified) and initializes `quantity_remaining = quantity_received`.
- **PO Status Advancement:** `trg_batch_received` increments `PurchaseOrderItem.quantity_received` (tracking total delivered volume, accepted and rejected) and updates the parent order status from `SENT` to `PARTIALLY_RECEIVED` or `RECEIVED`.

### 2.3 Automated Expiry Sweeps
- Nightly batch maintenance is scheduled through MySQL Event `ev_expire_batches` (calling stored procedure `ExpireBatches()`).
- The procedure iterates through batches where `expiry_date < CURDATE() AND quantity_remaining > 0`.
- For each expired batch, it writes an entry to `WastageLog` with `reason = 'EXPIRED'`, triggering `trg_wastage_deduct` to bring remaining quantity to zero.
- This prevents dead stock from showing as available in the POS or replenishment cursors.

### 2.4 ML Replenishment & Dynamic Safety Stock Scaling
- Replenishment proposals are generated by stored procedure `GenerateReorderSuggestions(p_model, p_review_days)`.
- The procedure queries `DemandForecast`, `ForecastAccuracyView`, `ProductClassView`, `usable_stock()`, and `on_order_qty()`.
- Effective coverage days are bounded by product shelf life:
  $$\text{cover\_days} = \min(\text{lead\_time\_days} + \text{review\_days}, \text{shelf\_life\_days})$$
- Safety stock scales dynamically based on the product's 90-day ABC revenue tier:
  $$\text{safety\_stock} = \text{service\_factor} \times \text{MAE} \times \sqrt{\text{cover\_days}}$$
  where $\text{service\_factor}$ is $2.0$ for Class A (~95% service level), $1.6$ for Class B (~90% service level), and $1.0$ for Class C (~80% service level).
- Reorder quantity is rounded up to the selected supplier's Minimum Order Quantity (MOQ).
- Managers review pending suggestions in the dashboard and execute `ApproveSuggestion(suggestion_id)`, which runs inside an atomic transaction with row-level locks to generate a confirmed `PurchaseOrder`.

### 2.5 Operational Analytics & Financial Visibility
- **ABC–XYZ Matrix (`ProductClassView`):** Uses SQL window functions (`SUM() OVER()`) to classify products by revenue contribution (ABC: 80% / 15% / 5%) and coefficient of variation of daily demand (XYZ: $<0.5$, $0.5\text{--}1.0$, $>1.0$).
- **Net Profitability (`ProductProfitView`):** Calculates product margin after deducting Cost of Goods Sold (COGS), write-off wastage costs, and vendor rejected goods costs:
  $$\text{Net Profit} = \text{Revenue} - \text{COGS} - \text{Wastage Cost} - \text{Rejection Cost}$$
- **Wholesale Price Benchmark:** Joins MySQL `SupplierScoreView` with MongoDB `market_prices` to compare contracted supplier effective costs against government Mandi wholesale benchmarks.

---

## 3. Relational Schema & 3NF Normalization

### 3.1 Entity-Relationship Diagram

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

### 3.2 Relational Tables (11 Tables in 3NF)

1. **`Supplier`**: Master registry of suppliers, licence numbers, validity dates, base lead times, and account status (`ACTIVE`, `SUSPENDED`).
2. **`Product`**: Master registry of SKU catalog, categories (`Fruit`, `Vegetable`, `Leafy Green`, `Other Edible`), unit of measure (`kg`, `bunch`, `piece`, `litre`), standard shelf life, and selling price.
3. **`SupplierProduct`**: Composite primary key `(supplier_id, product_id)` junction table capturing contracted agreed price and supplier MOQ.
4. **`PurchaseOrder`**: Header tracking supplier reference, order date, expected delivery date, and order status lifecycle (`DRAFT`, `SENT`, `PARTIALLY_RECEIVED`, `RECEIVED`, `CANCELLED`).
5. **`PurchaseOrderItem`**: Line-item details capturing `quantity_ordered`, trigger-maintained `quantity_received`, and contracted `unit_price`. Unique constraint on `(po_id, product_id)`.
6. **`StockBatch`**: Physical inventory batch records with arrival date, calculated expiry date, accepted quantity, rejected quantity, trigger-maintained `quantity_remaining`, invoice unit cost, and inspection grade (`A`, `B`, `C`).
7. **`Sale`**: Header tracking transaction timestamp and payment mode (`CASH`, `UPI`, `CARD`).
8. **`SaleItem`**: POS line items referencing specific batch IDs, allocated quantities, and historical price at time of sale.
9. **`WastageLog`**: Inventory write-off entries capturing batch reference, wasted quantity, loss reason (`EXPIRED`, `SPOILED`, `DAMAGED`), and logging timestamp.
10. **`DemandForecast`**: Model inference outputs storing product ID, target date, predicted volume, model identifier (`gbm`, `seasonal_naive`, `moving_average`), and execution run reference.
11. **`ReorderSuggestion`**: In-database algorithmic replenishment proposals linking product, selected supplier, suggested volume, safety stock metrics, and decision status (`PENDING`, `APPROVED`, `REJECTED`).

### 3.3 Normalization & Architectural Trade-Offs

- **Avoidance of Transitive Dependencies:** `StockBatch` and `SaleItem` intentionally omit direct foreign keys to `product_id` and `supplier_id`. Product and supplier associations are resolved transitively via `PurchaseOrderItem -> PurchaseOrder`. Materialized and logical views (`StockView`, `SaleDetailView`) present flattened representations for analytical consumers without introducing 3NF anomalies.
- **Historical Price Immutability:** `SaleItem.unit_price` preserves the actual point-in-time sales price rather than referencing `Product.selling_price`, ensuring that catalog price adjustments do not retroactively distort historical revenue.
- **Controlled Denormalizations:**
  1. `PurchaseOrderItem.quantity_received`: Maintained by `trg_batch_received` upon each `StockBatch` insertion.
  2. `StockBatch.quantity_remaining`: Initialized by `trg_batch_init` and decremented by `trg_saleitem_deduct` and `trg_wastage_deduct`.
  *Engineering Justification:* High-concurrency POS checkout lines and purchase order receipt checks execute on the hot transactional path. Maintaining running balances via atomic triggers prevents the database from performing expensive scans across `SaleItem` and `WastageLog` tables on every read.

---

## 4. Database Programmability & Concurrency Model

### 4.1 Trigger Invariants
The database implements seven active triggers enforcing domain constraints:
- `trg_batch_init` (`BEFORE INSERT ON StockBatch`): Automatically computes `expiry_date` from `Product.shelf_life_days` if null, and initializes `quantity_remaining = quantity_received`.
- `trg_batch_received` (`AFTER INSERT ON StockBatch`): Updates `PurchaseOrderItem.quantity_received` and recalculates `PurchaseOrder.status` to `PARTIALLY_RECEIVED` or `RECEIVED`.
- `trg_po_license_check` (`BEFORE INSERT ON PurchaseOrder`): Validates supplier food-safety licence validity (`license_valid_until >= CURDATE()`) and active account standing.
- `trg_saleitem_guard` (`BEFORE INSERT ON SaleItem`): Locks the target batch (`FOR UPDATE`), verifying that `expiry_date >= CURDATE()` and `quantity_remaining >= NEW.quantity`.
- `trg_saleitem_deduct` (`AFTER INSERT ON SaleItem`): Atomically decrements `StockBatch.quantity_remaining`.
- `trg_wastage_guard` (`BEFORE INSERT ON WastageLog`): Locks the batch and prevents write-offs exceeding current `quantity_remaining`.
- `trg_wastage_deduct` (`AFTER INSERT ON WastageLog`): Decrements `StockBatch.quantity_remaining`.

### 4.2 Stored Procedures & Functions
- **`usable_stock(p_product_id)` (Deterministic Function):** Returns non-expired remaining inventory across all active batches for a given product.
- **`on_order_qty(p_product_id)` (Deterministic Function):** Returns undelivered quantities from active purchase orders (`SENT`, `PARTIALLY_RECEIVED`).
- **`SellProduct(p_sale_id, p_product_id, p_qty, p_price)` (Procedure):** Executes multi-batch FEFO inventory deduction using an ordered cursor and error handling.
- **`GenerateReorderSuggestions(p_model, p_review_days)` (Procedure):** Evaluates multi-echelon replenishment parameters, computes dynamic buffer requirements, and populates `ReorderSuggestion`.
- **`ApproveSuggestion(p_sid)` (Procedure):** Manages atomic transition from a pending suggestion to a formal purchase order under row locking.
- **`ExpireBatches()` (Procedure):** Cursor-driven batch job that logs `EXPIRED` write-offs for batches that have passed their expiration date.

### 4.3 Database Role-Based Access Control (RBAC)
Database privileges follow the principle of least privilege using native MySQL roles (`db/schema.sql`):
- `'STAFF'`: Granted `SELECT` on master/order/batch tables and analytical views (`SaleDetailView`, `StockView`), `SELECT, INSERT` on `Sale` and `SaleItem`, plus `EXECUTE` on `SellProduct`, `usable_stock`, and `on_order_qty`.
- `'MANAGER'`: Granted operational `SELECT, INSERT, UPDATE, DELETE` on `grocery_db.*` plus `EXECUTE` on all 4 stored procedures and 2 functions.
- `'OWNER'`: Granted `ALL PRIVILEGES ON grocery_db.*`.

---

## 5. Document & Analytical Store (MongoDB)

MongoDB Community is deployed alongside MySQL to store unstructured feeds, experiment parameters, and audit records:

### 5.1 Collections Architecture
1. **`market_prices`**:
   - Ingests daily modal, minimum, and maximum wholesale commodity prices from agricultural markets (Mandi/APMC feeds).
   - Document structure: `{ product_id: 4, commodity: "Tomato", market: "Bengaluru APMC", date: "2026-12-03", min_price: 24.0, max_price: 32.0, modal_price: 28.5, unit: "kg" }`.
   - Used as an exogenous pricing feature in ML forecasting and for benchmark pricing in supplier scorecards.
2. **`forecast_runs`**:
   - Stores experiment artifacts for model versioning: feature sets, training hyper-parameters, train/test holdout windows, and per-product error metrics (MAE, WAPE).
   - Document references are linked to relational forecast rows via `DemandForecast.run_ref`.
3. **`audit_log`**:
   - Append-only event store capturing actor-tagged actions across system boundaries (`Manager`, `Staff`, `Owner`, `System`, `ml_forecast_pipeline`).
   - Schema: `{ actor: "Manager", action: "PO_CREATED", entity: "PurchaseOrder", entity_id: 1042, timestamp: "2026-12-03T18:15:00", details: { ... } }`.

### 5.2 Cross-Database Joins in the Application Layer
Because operational data is partitioned by access characteristics, analytics requiring cross-domain metrics perform coordinated aggregation in the FastAPI service:
- The **Supplier Scorecard** endpoint reads supplier delivery quality and effective unit cost from MySQL `SupplierScoreView`, then joins with the latest MongoDB `market_prices` modal rate to compute contract price variance against open-market wholesale prices.

---

## 6. Machine Learning Architecture & Evaluation

### 6.1 Forecasting Pipeline
Demand forecasting operates on daily time-series data extracted from `DailyProductSalesView`:
1. **Zero-Filled Continuity:** Missing dates are explicitly zero-filled. For slow-moving perishable items, omitted records indicate zero demand; ignoring missing dates would artificially bias sales averages upward.
2. **Feature Engineering:**
   - Temporal: Day of week, weekend binary flag, festival calendar indicator.
   - Autoregressive Lags: $t-1, t-7, t-14$ daily sales.
   - Rolling Aggregations: 7-day and 28-day rolling demand means.
   - Exogenous Economic Indicators: Active catalog retail price and wholesale market modal price.
3. **Walk-Forward Validation:** Training preserves strict temporal order. The final 28 days of available simulation history are held out as an unseen test window (4 non-overlapping 7-day folds) with no lookahead leakage.
4. **Model Architectures:**
   - Baseline 1: `seasonal_naive` (demand observed on the identical day of the preceding week).
   - Baseline 2: `moving_average` (7-day rolling window mean).
   - Champion Model: `GradientBoostingRegressor` (`scikit-learn`) optimized on `squared_error` loss (`n_estimators=120`, `learning_rate=0.05`, `max_depth=3`, `subsample=0.85`).

### 6.2 Empirical Backtest Results
To evaluate practical operational impact, a discrete-event policy simulator (`ml/backtest_experiment.py`) replayed 28 days (`2026-11-06` to `2026-12-03`) of held-out store operations under two replenishment policies:
1. **Fixed Reorder-Level Policy (Baseline):** Reorders a fixed MOQ-aligned quantity when usable + on-order inventory drops to or below historic mean daily sales $\times (\text{lead time} + 1.5)$.
2. **Forecast-Driven ABC-Weighted Policy (Production):** Dynamically resizes reorder quantities based on GBM predictions, walk-forward MAE uncertainty estimates, and ABC classification service factors.

**Quantitative Backtest Performance (`docs/backtest_results.json`):**
- **Wastage Volume Reduction:** Decreased total spoiled inventory from **447.5 units** to **318.0 units**, a **28.94% reduction** (-129.5 units).
- **Service Reliability / Stock-Out Days:** Reduced store-wide stock-out days from **10 days** to **1 day**, a **90.00% reduction**.
- **Unmet Customer Demand:** Decreased lost sales volume from **56.5 units** to **1.5 units** (-97.35%), raising mean per-SKU service level from **97.97% to 99.89%**.
- **Average Inventory Footprint:** Maintained nearly identical stock holding (803.04 units vs. 812.30 units, +1.15% due to `2.0×` Class A safety buffers on high-value SKUs).
- **Perishable Sensitivity:** High-turnover leafy greens showed major unit-spoilage savings; for example, Coriander wastage fell from **299.0 bunches** to **100.0 bunches** (**-66.6% wastage reduction**).

---

## 7. Indexing & Query Optimization Analysis

Database indexes were designed to optimize the primary high-throughput query profiles:

| Index Target | Key Definition | Optimized Workflows |
|---|---|---|
| `StockBatch` | `idx_stockbatch_expiry_remaining (expiry_date, quantity_remaining)` | FEFO checkout cursor (`SellProduct`), automated expiry sweep (`ExpireBatches`), usable stock calculation (`usable_stock`) |
| `StockBatch` | `idx_stockbatch_po_item (po_item_id)` | Join acceleration between batches and purchase orders |
| `PurchaseOrderItem` | `idx_poi_product (product_id)` | Reorder requirement resolution and inventory valuation views |
| `PurchaseOrderItem` | `idx_poi_po (po_id)` | Purchase order detail rendering |
| `SaleItem` | `idx_saleitem_batch (batch_id)` | Batch-level traceability and profitability joins |
| `SaleItem` | `idx_saleitem_sale (sale_id)` | Receipt generation and sales aggregation |
| `Sale` | `idx_sale_sold_at (sold_at)` | Time-windowed sales aggregations (`DailyProductSalesView`, `ProductClassView`) |
| `DemandForecast` | `idx_forecast_product_date (product_id, target_date)` | Stored procedure forecast retrieval during suggestion generation |
| `ReorderSuggestion` | `idx_reorder_status (status)` | Pending approval queue filtering |
| `WastageLog` | `idx_wastage_batch (batch_id)` | Spoilage attribution and net profit reconciliation |

### Performance Benchmark Highlights (Detailed in `docs/explain_report.md`)
- **Full Table Scan Elimination (`SaleItem` / `Sale`):** On 90-day windowed sales aggregations (`ProductClassView`), the composite query shifted from an unindexed full table scan across 13,454 rows (`cost = 15,522`) to an index `range` scan on `Sale.sold_at` driving index `ref` lookups into `SaleItem` (`cost = 7,294`, **53.0% cost reduction**).
- **Hot-Path FEFO Batch Allocation:** The cursor query driving `SellProduct` shifted from a full table scan and filesort across `StockBatch` (`cost = 313`, latency `0.288 ms`) to a tight range scan over `idx_stockbatch_expiry_remaining` (`cost = 37`, latency `0.0573 ms`), delivering an **8.5x optimizer cost reduction** and **~5.0x lower execution latency**, critically minimizing lock contention under `FOR UPDATE`.

---

## 8. Technology Stack & Deployment Architecture

```text
├── Presentation Layer:
│   └── Vanilla HTML5, Modern CSS, JavaScript (ES6+), Chart.js (Zero-build client)
├── Application Services Layer:
│   └── FastAPI, Uvicorn, Pydantic, Python 3.11+
├── Machine Learning Layer:
│   └── scikit-learn (GradientBoostingRegressor), pandas, numpy
├── Data Stores:
│   ├── MySQL 8.0+ (InnoDB, Triggers, Stored Procedures, Functions, Views, Scheduled Events)
│   └── MongoDB Community Server (NoSQL Document Store, PyMongo Driver)
└── Verification & Testing:
    └── pytest, FastAPI TestClient, Faker
```

### Security & Operational Considerations
1. **Explicit Transaction & Connection Lifecycle:** Relational database connections are managed via `mysql_cursor()` (`backend/db.py`) with `autocommit=False`, automatic commit/rollback handling, and guaranteed cursor/connection cleanup on exit.
2. **Transaction Boundaries:** Financial and inventory mutations (e.g., POS checkouts and PO approvals) run inside explicit `START TRANSACTION ... COMMIT` blocks with rollback handlers on SQLEXCEPTION.
3. **Environment Isolation:** Database credentials and operational ports are decoupled into `.env` configurations.
