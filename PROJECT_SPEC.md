# AI-Driven Grocery Inventory Management and Analysis System
### DBMS Laboratory Project — Full Project Reference

> **How to use this file:** paste it at the start of a new chat as the complete project context. Everything needed to continue (requirements, confirmed decisions, schema, SQL objects, NoSQL design, AI component, data plan, stack, risks) is below. Items not yet decided are listed in Section 1.3.

---

## 1. Project Context

### 1.1 Course requirements this project must satisfy (DBMS Lab circular, dated 09-09-2026)
- **Team:** same batch, every member contributes. The circular says 3 per team; this team is **2 people**.
- **Domain:** real-world application with enough scope for database design and implementation. **Minimum 5–6 entity types** in the ER diagram. Repetition of the same topic across teams should be avoided.
- **Database deliverables:** problem definition and objectives; entities, attributes, relationships; ER diagram; relational schema; primary and foreign keys; normalization; SQL implementation; creation and manipulation of tables; queries including joins and subqueries; views, functions/procedures and triggers; transaction management and indexing wherever applicable.
- **SQL + NoSQL integration is mandatory.** SQL for structured transactional data, NoSQL for semi-structured or high-volume data, with **meaningful interaction** between the two.
- **Innovative component (at least one):** AI/ML, NLP, Blockchain, or AR/VR. It must address a genuine problem in the domain and be **integrated with the database/application**. A bolted-on feature does not count.
- **Evaluation:** per the DBMS Laboratory Manual and its criteria.
- **Instructions:** every member must be able to explain all modules; the database design must be original; copying without understanding is discouraged; the project must demonstrate practical use of DBMS course concepts; all members take part in the demo and viva.

### 1.2 Confirmed decisions
- **Topic:** AI-Driven Grocery Inventory Management and Analysis System (perishable-aware) — a grocery store selling fruits, vegetables, leafy greens and other edible items.
- **Team:** 2 people.
- **Databases:** MySQL 8 (relational) + MongoDB (NoSQL).
- **Innovative component:** AI/ML — **demand forecasting + replenishment recommendation**, integrated into the database through stored procedures (Section 6).
- **Quality of incoming goods** is graded **manually** by staff (A/B/C + rejected quantity).
- **ML approach:** classical ML (baselines + one gradient-boosting model). No deep learning is needed.
- **Analysis layer:** ABC–XYZ product classification (feeds the safety-stock factor in the reorder procedure) and net profit per product after wastage and rejected goods (Sections 5.7, 7.3).

### 1.3 Not yet decided (to plan in the next chat)
Work split between the two members, timeline, how the ER diagram will be drawn, the seed-data generator, the UI scope, and the API design.

---

## 2. Direction and Rationale

- This is a **perishable-goods supply chain**: suppliers → purchase orders → stock batches with expiry dates → sales → wastage. The database is the star; AI is one integrated component.
- **Pitch the AI as a closed loop, not as "sales prediction"** (which is the most common student ML add-on):
  1. Forecasts are stored in the database.
  2. A stored procedure combines the forecast with live stock, supplier lead time, shelf life and the product's ABC class to produce reorder suggestions.
  3. A manager approves a suggestion, and a purchase order is created.
  4. Goods arrive; sales and wastage are logged; those feed the next forecast.
- **Measurable outcome:** less wastage and fewer stock-outs than a fixed reorder-level policy.
- **Ideas considered and parked:**
  - Blockchain farm-to-shelf traceability is a possible fit but adds a whole new stack for two people.
  - NLP on notes is a weak fit.
  - Supplier-price anomaly detection is an optional extension.
  - Near-expiry markdown suggestions are cheap and come from the same forecasts, so they are included as an extension.

### Glossary
- **FEFO:** first-expired, first-out — sell the batch that expires soonest.
- **MOQ:** minimum order quantity a supplier accepts.
- **MAE / WAPE:** mean absolute error / weighted absolute percentage error (sum of absolute errors ÷ sum of actuals). WAPE is used instead of MAPE because slow movers have zero-sales days.
- **Effective cost:** total spend on a supplier's deliveries ÷ accepted quantity, so rejected goods raise it. This is the price-versus-quality metric.
- **ABC class:** products ranked by revenue over the last 90 days. A = the products that make up the first 80% of revenue, B = the next 15%, C = the last 5%.
- **XYZ class:** demand variability = standard deviation ÷ mean of daily sales over 90 days, zero-sales days included. X < 0.5, Y 0.5–1.0, Z > 1.0 (conventional cut-offs; tune on your data).
- **Net profit (per product):** revenue − cost of goods sold − cost of written-off stock − cost of rejected goods (rejected goods are treated as paid for, the same assumption as effective cost).

---

## 3. Guideline Compliance Map

| Requirement | How it is met |
|---|---|
| 5–6+ entities, ER, PK/FK | 11 tables (minimum is 5–6; further cuts in Section 10) |
| Normalization | 3NF with deliberate, justified denormalizations (Section 4.4) |
| Joins/subqueries, views, functions/procedures, triggers | Section 5 |
| Transactions, indexing | FEFO sale and PO-approval transactions with row locking; index plan + `EXPLAIN` |
| SQL + NoSQL with meaningful interaction | MongoDB holds market prices, forecast-run metadata, audit log; both stores feed the forecast and supplier analytics (Section 6) |
| Innovative component integrated with DB | Forecasts live in a table; procedures consume them to create suggestions and POs (Section 7) |
| Analysis (ABC–XYZ, net profit) | A window-function view sets each product's safety-stock factor inside `GenerateReorderSuggestions`; a profitability view joins sales, wastage and rejected goods (Section 5.7) |

**What to demonstrate in the viva**
- ER diagram, schema and the normalization reasoning.
- A FEFO sale spanning two batches.
- The expired-licence trigger blocking a purchase order.
- The nightly expiry event writing off stock.
- Reorder suggestions generated from forecasts, then approved into a purchase order.
- The forecast-versus-baseline accuracy view and the wastage comparison between policies.
- The ABC class of a product changing the safety stock on its reorder suggestion.
- The profitability view exposing a high-revenue product whose net margin is weak after wastage (sample query 7).

---

## 4. Data Model

### 4.1 Modules and roles
- **Procurement:** supplier catalogue, POs, reorder suggestions.
- **Receiving:** goods receipt, A/B/C grading, rejected quantity, expiry calculation.
- **Inventory:** batches sold FEFO, expiry write-offs.
- **Sales:** billing against batches.
- **Analytics/AI:** supplier scorecard, forecast accuracy, replenishment, ABC–XYZ classification, net profit per product.
- **Access control:** no application user table and no login screen (trimmed). Show MySQL `CREATE ROLE` / `GRANT` for OWNER, MANAGER and STAFF as a cheap extra DBMS concept. Who-did-what goes to the Mongo `audit_log`.

### 4.2 Tables and relationships

**Tables:** Supplier, Product, SupplierProduct (M:N junction with agreed price and MOQ), PurchaseOrder, PurchaseOrderItem, StockBatch, Sale, SaleItem, WastageLog, DemandForecast, ReorderSuggestion.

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
Attributes for every entity are in the DDL below. `Product.category` is a fixed four-value enum, not an entity.

Notes:
- One sale line can span several batches under FEFO.
- A PO item can be delivered in several batches (partial deliveries).
- Under the current design a suggestion becomes at most one PO.

### 4.3 Relational Schema (MySQL 8.0.13+, DDL)

```sql
CREATE TABLE Supplier (
  supplier_id INT AUTO_INCREMENT PRIMARY KEY, name VARCHAR(100) NOT NULL,
  phone VARCHAR(15), location VARCHAR(150), license_no VARCHAR(40),   -- food-safety licence number (e.g. FSSAI)
  license_valid_until DATE NOT NULL, lead_time_days INT NOT NULL DEFAULT 1,
  status ENUM('ACTIVE','SUSPENDED') DEFAULT 'ACTIVE');

CREATE TABLE Product (
  product_id INT AUTO_INCREMENT PRIMARY KEY,
  category ENUM('Fruit','Vegetable','Leafy Green','Other Edible') NOT NULL,   -- fixed list, not a table
  name VARCHAR(100) UNIQUE NOT NULL, unit ENUM('kg','bunch','piece','litre') NOT NULL,
  shelf_life_days INT NOT NULL, selling_price DECIMAL(8,2) NOT NULL);

CREATE TABLE SupplierProduct (
  supplier_id INT NOT NULL, product_id INT NOT NULL,
  agreed_price DECIMAL(8,2) NOT NULL, min_order_qty DECIMAL(8,2) NOT NULL DEFAULT 1,
  PRIMARY KEY (supplier_id, product_id),
  FOREIGN KEY (supplier_id) REFERENCES Supplier(supplier_id),
  FOREIGN KEY (product_id)  REFERENCES Product(product_id));

CREATE TABLE PurchaseOrder (
  po_id INT AUTO_INCREMENT PRIMARY KEY, supplier_id INT NOT NULL,
  order_date DATE NOT NULL DEFAULT (CURRENT_DATE), expected_date DATE NOT NULL,
  status ENUM('DRAFT','SENT','PARTIALLY_RECEIVED','RECEIVED','CANCELLED') DEFAULT 'DRAFT',
  FOREIGN KEY (supplier_id) REFERENCES Supplier(supplier_id));

CREATE TABLE PurchaseOrderItem (
  po_item_id INT AUTO_INCREMENT PRIMARY KEY, po_id INT NOT NULL, product_id INT NOT NULL,
  quantity_ordered DECIMAL(10,2) NOT NULL, quantity_received DECIMAL(10,2) NOT NULL DEFAULT 0,
  unit_price DECIMAL(8,2) NOT NULL, UNIQUE (po_id, product_id),
  FOREIGN KEY (po_id) REFERENCES PurchaseOrder(po_id),
  FOREIGN KEY (product_id) REFERENCES Product(product_id));

CREATE TABLE StockBatch (
  batch_id INT AUTO_INCREMENT PRIMARY KEY, po_item_id INT NOT NULL,
  received_on DATE NOT NULL, expiry_date DATE,            -- trigger fills from shelf life if NULL
  quantity_received DECIMAL(10,2) NOT NULL,               -- accepted quantity
  quantity_rejected DECIMAL(10,2) NOT NULL DEFAULT 0,
  quantity_remaining DECIMAL(10,2),                       -- trigger-initialised, then maintained
  unit_cost DECIMAL(8,2) NOT NULL,                        -- actual invoice cost
  quality_grade ENUM('A','B','C') NOT NULL,               -- manual inspection at receipt
  FOREIGN KEY (po_item_id) REFERENCES PurchaseOrderItem(po_item_id));

CREATE TABLE Sale (
  sale_id INT AUTO_INCREMENT PRIMARY KEY,
  sold_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  payment_mode ENUM('CASH','UPI','CARD') NOT NULL);

CREATE TABLE SaleItem (
  sale_item_id INT AUTO_INCREMENT PRIMARY KEY, sale_id INT NOT NULL, batch_id INT NOT NULL,
  quantity DECIMAL(10,2) NOT NULL, unit_price DECIMAL(8,2) NOT NULL,   -- price at time of sale
  FOREIGN KEY (sale_id) REFERENCES Sale(sale_id),
  FOREIGN KEY (batch_id) REFERENCES StockBatch(batch_id));

CREATE TABLE WastageLog (
  wastage_id INT AUTO_INCREMENT PRIMARY KEY, batch_id INT NOT NULL,
  quantity DECIMAL(10,2) NOT NULL, reason ENUM('EXPIRED','SPOILED','DAMAGED') NOT NULL,
  logged_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,   -- nightly expiry rows use reason EXPIRED
  FOREIGN KEY (batch_id) REFERENCES StockBatch(batch_id));

CREATE TABLE DemandForecast (
  forecast_id INT AUTO_INCREMENT PRIMARY KEY, product_id INT NOT NULL, target_date DATE NOT NULL,
  predicted_qty DECIMAL(10,2) NOT NULL, model_name VARCHAR(40) NOT NULL,   -- 'seasonal_naive','gbm'
  run_ref VARCHAR(50) NOT NULL,                                            -- MongoDB forecast_runs id
  generated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  UNIQUE (product_id, target_date, model_name, run_ref),
  FOREIGN KEY (product_id) REFERENCES Product(product_id));

CREATE TABLE ReorderSuggestion (
  suggestion_id INT AUTO_INCREMENT PRIMARY KEY, product_id INT NOT NULL, supplier_id INT NOT NULL,
  suggested_qty DECIMAL(10,2) NOT NULL, forecast_cover_qty DECIMAL(10,2), usable_stock DECIMAL(10,2),
  status ENUM('PENDING','APPROVED','REJECTED') DEFAULT 'PENDING',
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, decided_at TIMESTAMP NULL, po_id INT,
  FOREIGN KEY (product_id) REFERENCES Product(product_id),
  FOREIGN KEY (supplier_id) REFERENCES Supplier(supplier_id),
  FOREIGN KEY (po_id) REFERENCES PurchaseOrder(po_id));
```

### 4.4 Normalization notes (for the report)
- `StockBatch` and `SaleItem` do **not** store product or supplier. Both are derivable through `po_item → po`, so storing them would be a transitive dependency. Flattening views supply them instead.
- PO totals are not stored; they are computed.
- `SupplierProduct.agreed_price` depends on the whole composite key (supplier, product) — the 2NF example.
- `SaleItem.unit_price` is a historical fact (price at time of sale), not redundancy.
- **Two deliberate denormalizations**, kept in sync by triggers: `PurchaseOrderItem.quantity_received` and `StockBatch.quantity_remaining`. Reason: FEFO and PO status need them on every read. Include a reconciliation query that recomputes them from `SaleItem`, `WastageLog` and receipts.
- **Entities deliberately not created:** `Category` is a fixed four-value enum on `Product` (a two-column lookup table adds no design value). There is no `AppUser`: the actor trail lives in the Mongo `audit_log`, and access control uses MySQL roles.

---

## 5. SQL Features

Wrap each object below in `DELIMITER //`.

### 5.1 Triggers
```sql
-- batch initialisation: remaining = accepted qty; expiry = received_on + shelf life
CREATE TRIGGER trg_batch_init BEFORE INSERT ON StockBatch FOR EACH ROW
BEGIN
  DECLARE v_shelf INT;
  SET NEW.quantity_remaining = NEW.quantity_received;
  IF NEW.expiry_date IS NULL THEN
    SELECT p.shelf_life_days INTO v_shelf
    FROM PurchaseOrderItem poi JOIN Product p ON p.product_id = poi.product_id
    WHERE poi.po_item_id = NEW.po_item_id;
    SET NEW.expiry_date = DATE_ADD(NEW.received_on, INTERVAL v_shelf DAY);
  END IF;
END//

-- receipt updates PO item + PO status (rejected goods still count as delivered)
CREATE TRIGGER trg_batch_received AFTER INSERT ON StockBatch FOR EACH ROW
BEGIN
  DECLARE v_po INT;
  SELECT po_id INTO v_po FROM PurchaseOrderItem WHERE po_item_id = NEW.po_item_id;
  UPDATE PurchaseOrderItem
     SET quantity_received = quantity_received + NEW.quantity_received + NEW.quantity_rejected
   WHERE po_item_id = NEW.po_item_id;
  UPDATE PurchaseOrder
     SET status = IF(EXISTS (SELECT 1 FROM PurchaseOrderItem
                             WHERE po_id = v_po AND quantity_received < quantity_ordered),
                     'PARTIALLY_RECEIVED','RECEIVED')
   WHERE po_id = v_po;
END//

-- business rule: no orders to suppliers with an expired food-safety licence
CREATE TRIGGER trg_po_license_check BEFORE INSERT ON PurchaseOrder FOR EACH ROW
BEGIN
  DECLARE v_valid DATE; DECLARE v_status VARCHAR(10);
  SELECT license_valid_until, status INTO v_valid, v_status FROM Supplier WHERE supplier_id = NEW.supplier_id;
  IF v_valid < CURDATE() OR v_status = 'SUSPENDED' THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Supplier licence expired or supplier suspended';
  END IF;
END//

-- stock guard: the DB refuses to sell expired or insufficient stock, even if the app is bypassed
CREATE TRIGGER trg_saleitem_guard BEFORE INSERT ON SaleItem FOR EACH ROW
BEGIN
  DECLARE v_rem DECIMAL(10,2); DECLARE v_exp DATE;
  SELECT quantity_remaining, expiry_date INTO v_rem, v_exp
  FROM StockBatch WHERE batch_id = NEW.batch_id FOR UPDATE;
  IF v_exp < CURDATE() THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Batch expired'; END IF;
  IF v_rem < NEW.quantity THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Insufficient batch quantity'; END IF;
END//

CREATE TRIGGER trg_saleitem_deduct AFTER INSERT ON SaleItem FOR EACH ROW
  UPDATE StockBatch SET quantity_remaining = quantity_remaining - NEW.quantity
  WHERE batch_id = NEW.batch_id//

CREATE TRIGGER trg_wastage_deduct AFTER INSERT ON WastageLog FOR EACH ROW
  UPDATE StockBatch SET quantity_remaining = quantity_remaining - NEW.quantity
  WHERE batch_id = NEW.batch_id//
```

### 5.2 Functions
```sql
CREATE FUNCTION usable_stock(p_product_id INT) RETURNS DECIMAL(10,2) READS SQL DATA
BEGIN
  DECLARE v DECIMAL(10,2);
  SELECT COALESCE(SUM(sb.quantity_remaining),0) INTO v
  FROM StockBatch sb JOIN PurchaseOrderItem poi ON poi.po_item_id = sb.po_item_id
  WHERE poi.product_id = p_product_id AND sb.expiry_date >= CURDATE();
  RETURN v;
END//

CREATE FUNCTION on_order_qty(p_product_id INT) RETURNS DECIMAL(10,2) READS SQL DATA
BEGIN
  DECLARE v DECIMAL(10,2);
  SELECT COALESCE(SUM(poi.quantity_ordered - poi.quantity_received),0) INTO v
  FROM PurchaseOrderItem poi JOIN PurchaseOrder po ON po.po_id = poi.po_id
  WHERE poi.product_id = p_product_id AND po.status IN ('SENT','PARTIALLY_RECEIVED');
  RETURN v;
END//
```

### 5.3 Procedure 1 — FEFO sale line
The app opens the transaction, inserts the `Sale` row, calls this once per cart line, then commits. Any error rolls the whole sale back.
```sql
CREATE PROCEDURE SellProduct(IN p_sale_id INT, IN p_product_id INT, IN p_qty DECIMAL(10,2), IN p_price DECIMAL(8,2))
BEGIN
  DECLARE v_needed DECIMAL(10,2) DEFAULT p_qty;
  DECLARE v_batch INT; DECLARE v_avail DECIMAL(10,2); DECLARE v_take DECIMAL(10,2);
  DECLARE v_done BOOLEAN DEFAULT FALSE;
  DECLARE cur CURSOR FOR
    SELECT sb.batch_id, sb.quantity_remaining
    FROM StockBatch sb JOIN PurchaseOrderItem poi ON poi.po_item_id = sb.po_item_id
    WHERE poi.product_id = p_product_id AND sb.quantity_remaining > 0 AND sb.expiry_date >= CURDATE()
    ORDER BY sb.expiry_date, sb.batch_id;
  DECLARE CONTINUE HANDLER FOR NOT FOUND SET v_done = TRUE;

  OPEN cur;
  alloc: LOOP
    FETCH cur INTO v_batch, v_avail;
    IF v_done OR v_needed <= 0 THEN LEAVE alloc; END IF;
    SET v_take = LEAST(v_needed, v_avail);
    INSERT INTO SaleItem (sale_id, batch_id, quantity, unit_price) VALUES (p_sale_id, v_batch, v_take, p_price);
    SET v_needed = v_needed - v_take;
  END LOOP;
  CLOSE cur;
  IF v_needed > 0 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Insufficient stock'; END IF;
END//
```

### 5.4 Procedure 2 — the AI-to-database bridge (forecasts → suggestions)
```sql
CREATE PROCEDURE GenerateReorderSuggestions(IN p_model VARCHAR(40), IN p_review_days INT)
BEGIN
  DECLARE v_done BOOLEAN DEFAULT FALSE;
  DECLARE v_pid INT; DECLARE v_shelf INT; DECLARE v_sup INT; DECLARE v_lead INT;
  DECLARE v_moq DECIMAL(8,2); DECLARE v_cover INT; DECLARE v_demand DECIMAL(10,2);
  DECLARE v_mae DECIMAL(10,2); DECLARE v_safety DECIMAL(10,2); DECLARE v_need DECIMAL(10,2);
  DECLARE v_abc CHAR(1); DECLARE v_factor DECIMAL(3,1);
  DECLARE cur CURSOR FOR SELECT product_id, shelf_life_days FROM Product;
  DECLARE CONTINUE HANDLER FOR NOT FOUND SET v_done = TRUE;

  OPEN cur;
  read_loop: LOOP
    FETCH cur INTO v_pid, v_shelf;
    IF v_done THEN LEAVE read_loop; END IF;

    SET v_sup = NULL;                              -- best eligible supplier by score, then cost
    SELECT sc.supplier_id, s.lead_time_days, sp.min_order_qty INTO v_sup, v_lead, v_moq
    FROM SupplierScoreView sc
    JOIN Supplier s ON s.supplier_id = sc.supplier_id
    JOIN SupplierProduct sp ON sp.supplier_id = sc.supplier_id AND sp.product_id = sc.product_id
    WHERE sc.product_id = v_pid AND s.status = 'ACTIVE' AND s.license_valid_until >= CURDATE()
    ORDER BY sc.score DESC, sc.effective_cost ASC LIMIT 1;
    SET v_done = FALSE;      -- trap: an empty SELECT...INTO also trips the NOT FOUND handler
    IF v_sup IS NULL THEN ITERATE read_loop; END IF;

    SET v_cover = LEAST(v_lead + p_review_days, v_shelf);   -- never cover beyond shelf life

    SELECT COALESCE(SUM(predicted_qty),0) INTO v_demand FROM DemandForecast
    WHERE product_id = v_pid AND model_name = p_model
      AND target_date BETWEEN CURDATE() AND DATE_ADD(CURDATE(), INTERVAL v_cover DAY)
      AND generated_at = (SELECT MAX(generated_at) FROM DemandForecast
                          WHERE product_id = v_pid AND model_name = p_model);

    SELECT COALESCE(MAX(mae),0) INTO v_mae FROM ForecastAccuracyView
    WHERE product_id = v_pid AND model_name = p_model;
    SELECT COALESCE(MAX(abc_class),'C') INTO v_abc FROM ProductClassView WHERE product_id = v_pid;
    SET v_factor = CASE v_abc WHEN 'A' THEN 2.0 WHEN 'B' THEN 1.6 ELSE 1.0 END;  -- ~95% / 90% / 80% service level
    SET v_safety = v_factor * v_mae * SQRT(v_cover);  -- sigma is roughly 1.25 x MAE

    SET v_need = v_demand + v_safety - usable_stock(v_pid) - on_order_qty(v_pid);
    DELETE FROM ReorderSuggestion WHERE product_id = v_pid AND status = 'PENDING';
    IF v_need > 0 THEN
      SET v_need = CEIL(v_need / v_moq) * v_moq;
      INSERT INTO ReorderSuggestion (product_id, supplier_id, suggested_qty, forecast_cover_qty, usable_stock)
      VALUES (v_pid, v_sup, v_need, v_demand, usable_stock(v_pid));
    END IF;
  END LOOP;
  CLOSE cur;
END//
```

### 5.5 Procedure 3 — approval as a transaction
The licence trigger can abort it, and the whole transaction rolls back.
```sql
CREATE PROCEDURE ApproveSuggestion(IN p_sid INT)
BEGIN
  DECLARE v_prod INT; DECLARE v_sup INT; DECLARE v_qty DECIMAL(10,2); DECLARE v_status VARCHAR(10);
  DECLARE v_lead INT; DECLARE v_price DECIMAL(8,2); DECLARE v_po INT;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;

  START TRANSACTION;
    SELECT product_id, supplier_id, suggested_qty, status INTO v_prod, v_sup, v_qty, v_status
    FROM ReorderSuggestion WHERE suggestion_id = p_sid FOR UPDATE;
    IF v_status <> 'PENDING' THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Already decided'; END IF;

    SELECT lead_time_days INTO v_lead FROM Supplier WHERE supplier_id = v_sup;
    SELECT agreed_price INTO v_price FROM SupplierProduct WHERE supplier_id = v_sup AND product_id = v_prod;

    INSERT INTO PurchaseOrder (supplier_id, expected_date, status)
    VALUES (v_sup, DATE_ADD(CURDATE(), INTERVAL v_lead DAY), 'SENT');
    SET v_po = LAST_INSERT_ID();
    INSERT INTO PurchaseOrderItem (po_id, product_id, quantity_ordered, unit_price) VALUES (v_po, v_prod, v_qty, v_price);
    UPDATE ReorderSuggestion SET status = 'APPROVED', decided_at = NOW(), po_id = v_po WHERE suggestion_id = p_sid;
  COMMIT;
END//
```

### 5.6 Scheduled event (needs `SET GLOBAL event_scheduler = ON`)
A single `INSERT … SELECT FROM StockBatch` fails here (error 1442), because `trg_wastage_deduct` updates `StockBatch` while the same statement is reading it. The job therefore loops with a cursor and inserts one row at a time.
```sql
CREATE PROCEDURE ExpireBatches()
BEGIN
  DECLARE v_done BOOLEAN DEFAULT FALSE; DECLARE v_batch INT; DECLARE v_qty DECIMAL(10,2);
  DECLARE cur CURSOR FOR SELECT batch_id, quantity_remaining FROM StockBatch
                         WHERE expiry_date < CURDATE() AND quantity_remaining > 0;
  DECLARE CONTINUE HANDLER FOR NOT FOUND SET v_done = TRUE;
  OPEN cur;
  expire_loop: LOOP
    FETCH cur INTO v_batch, v_qty;
    IF v_done THEN LEAVE expire_loop; END IF;
    INSERT INTO WastageLog (batch_id, quantity, reason) VALUES (v_batch, v_qty, 'EXPIRED');
  END LOOP;
  CLOSE cur;
END//

CREATE EVENT ev_expire_batches ON SCHEDULE EVERY 1 DAY STARTS CURRENT_TIMESTAMP + INTERVAL 1 DAY
DO CALL ExpireBatches()//
```

### 5.7 Views
```sql
CREATE VIEW SaleDetailView AS
SELECT si.sale_id, s.sold_at, si.batch_id, p.product_id, p.name AS product_name, p.category,
       po.supplier_id, sup.name AS supplier_name, si.quantity, si.unit_price, si.quantity*si.unit_price AS line_total
FROM SaleItem si JOIN Sale s ON s.sale_id = si.sale_id
JOIN StockBatch sb ON sb.batch_id = si.batch_id
JOIN PurchaseOrderItem poi ON poi.po_item_id = sb.po_item_id
JOIN PurchaseOrder po ON po.po_id = poi.po_id JOIN Supplier sup ON sup.supplier_id = po.supplier_id
JOIN Product p ON p.product_id = poi.product_id;

CREATE VIEW StockView AS
SELECT sb.batch_id, p.product_id, p.name AS product_name, po.supplier_id, sb.received_on, sb.expiry_date,
       DATEDIFF(sb.expiry_date, CURDATE()) AS days_to_expiry, sb.quantity_remaining, sb.quality_grade
FROM StockBatch sb JOIN PurchaseOrderItem poi ON poi.po_item_id = sb.po_item_id
JOIN PurchaseOrder po ON po.po_id = poi.po_id JOIN Product p ON p.product_id = poi.product_id;

CREATE VIEW DailyProductSalesView AS      -- forecasting input (days with no sales are absent: fill zeros in Python)
SELECT product_id, DATE(sold_at) AS sale_date, SUM(quantity) AS qty_sold, SUM(line_total) AS revenue
FROM SaleDetailView GROUP BY product_id, DATE(sold_at);

CREATE VIEW SupplierScoreView AS
SELECT po.supplier_id, poi.product_id,
  AVG(sb.quality_grade = 'A') AS pct_grade_a,
  SUM(sb.quantity_rejected) / NULLIF(SUM(sb.quantity_received + sb.quantity_rejected),0) AS rejection_rate,
  AVG(sb.received_on <= po.expected_date) AS on_time_rate,
  SUM(sb.unit_cost * (sb.quantity_received + sb.quantity_rejected)) / NULLIF(SUM(sb.quantity_received),0) AS effective_cost,
  ROUND(100 * (0.40 * AVG(sb.quality_grade = 'A')
             + 0.30 * (1 - COALESCE(SUM(sb.quantity_rejected) / NULLIF(SUM(sb.quantity_received + sb.quantity_rejected),0),0))
             + 0.30 * AVG(sb.received_on <= po.expected_date)), 1) AS score
FROM PurchaseOrder po JOIN PurchaseOrderItem poi ON poi.po_id = po.po_id
JOIN StockBatch sb ON sb.po_item_id = poi.po_item_id
GROUP BY po.supplier_id, poi.product_id;

CREATE VIEW ForecastAccuracyView AS      -- only scores forecasts whose date has passed
SELECT f.product_id, f.model_name,
       AVG(ABS(f.predicted_qty - COALESCE(a.qty_sold,0))) AS mae,
       SUM(ABS(f.predicted_qty - COALESCE(a.qty_sold,0))) / NULLIF(SUM(COALESCE(a.qty_sold,0)),0) AS wape
FROM DemandForecast f
LEFT JOIN DailyProductSalesView a ON a.product_id = f.product_id AND a.sale_date = f.target_date
WHERE f.target_date < CURDATE() GROUP BY f.product_id, f.model_name;
```
The supplier score weights (0.40 quality / 0.30 low rejection / 0.30 on-time) are starting values to tune. Price enters through `effective_cost` and as the tie-breaker in the suggestion procedure.

**Analysis views**
```sql
CREATE VIEW ProductClassView AS      -- ABC by revenue share, XYZ by demand variability (last 90 days)
WITH rev AS (
  SELECT product_id, SUM(revenue) AS revenue FROM DailyProductSalesView
  WHERE sale_date >= CURDATE() - INTERVAL 90 DAY GROUP BY product_id),
abc AS (
  SELECT product_id, revenue,
         (SUM(revenue) OVER (ORDER BY revenue DESC, product_id) - revenue) / SUM(revenue) OVER () AS prev_share
  FROM rev),
xyz AS (    -- zero-sales days count: std dev from sums of squares over a fixed 90-day window
  SELECT product_id,
         SQRT(GREATEST(SUM(qty_sold*qty_sold)/90 - POW(SUM(qty_sold)/90, 2), 0)) / NULLIF(SUM(qty_sold)/90, 0) AS cv
  FROM DailyProductSalesView WHERE sale_date >= CURDATE() - INTERVAL 90 DAY GROUP BY product_id)
SELECT a.product_id, a.revenue,
       CASE WHEN a.prev_share < 0.80 THEN 'A' WHEN a.prev_share < 0.95 THEN 'B' ELSE 'C' END AS abc_class,
       x.cv,
       CASE WHEN x.cv < 0.5 THEN 'X' WHEN x.cv < 1.0 THEN 'Y' ELSE 'Z' END AS xyz_class
FROM abc a JOIN xyz x ON x.product_id = a.product_id;

CREATE VIEW ProductProfitView AS      -- net profit per product after wastage and rejected goods
WITH s AS (
  SELECT poi.product_id, SUM(si.quantity*si.unit_price) AS revenue, SUM(si.quantity*sb.unit_cost) AS cogs
  FROM SaleItem si JOIN StockBatch sb ON sb.batch_id = si.batch_id
  JOIN PurchaseOrderItem poi ON poi.po_item_id = sb.po_item_id GROUP BY poi.product_id),
w AS (
  SELECT poi.product_id, SUM(wl.quantity*sb.unit_cost) AS waste_cost
  FROM WastageLog wl JOIN StockBatch sb ON sb.batch_id = wl.batch_id
  JOIN PurchaseOrderItem poi ON poi.po_item_id = sb.po_item_id GROUP BY poi.product_id),
r AS (
  SELECT poi.product_id, SUM(sb.quantity_rejected*sb.unit_cost) AS reject_cost
  FROM StockBatch sb JOIN PurchaseOrderItem poi ON poi.po_item_id = sb.po_item_id GROUP BY poi.product_id),
t AS (
  SELECT p.product_id, p.name AS product_name, p.category,
         COALESCE(s.revenue,0) AS revenue, COALESCE(s.cogs,0) AS cogs,
         COALESCE(w.waste_cost,0) AS waste_cost, COALESCE(r.reject_cost,0) AS reject_cost
  FROM Product p LEFT JOIN s ON s.product_id = p.product_id
  LEFT JOIN w ON w.product_id = p.product_id LEFT JOIN r ON r.product_id = p.product_id)
SELECT t.*, t.revenue - t.cogs - t.waste_cost - t.reject_cost AS net_profit,
       ROUND(100 * (t.revenue - t.cogs - t.waste_cost - t.reject_cost) / NULLIF(t.revenue,0), 1) AS net_margin_pct
FROM t;
```
Notes for the viva:
- ABC uses the cumulative share *before* each product, so the product that crosses 80% is still class A. Cut-offs (80/95 and 0.5/1.0) are conventional starting values to tune. A product with no sales in 90 days is absent from the view; the procedure defaults it to C.
- Revenue, wastage and rejects are aggregated separately and then joined. Joining `SaleItem` and `WastageLog` directly would multiply rows and double count.

### 5.8 Index plan
- `StockBatch (expiry_date, quantity_remaining)` and `(po_item_id)`
- `PurchaseOrderItem (product_id)` and `(po_id)`
- `SaleItem (batch_id)` and `(sale_id)`
- `Sale (sold_at)`
- `DemandForecast (product_id, target_date)`
- `ReorderSuggestion (status)`
- `WastageLog (batch_id)`

Show `EXPLAIN` on the daily-sales aggregation before and after adding them.

### 5.9 Sample queries
```sql
-- 1. Best-selling source for a product
SELECT supplier_name, SUM(quantity) AS sold FROM SaleDetailView
WHERE product_name = 'Coriander' GROUP BY supplier_id, supplier_name ORDER BY sold DESC LIMIT 1;

-- 2. Wastage % per supplier
SELECT sup.name, ROUND(100 * SUM(w.quantity) / SUM(sb.quantity_received), 1) AS wastage_pct
FROM WastageLog w JOIN StockBatch sb ON sb.batch_id = w.batch_id
JOIN PurchaseOrderItem poi ON poi.po_item_id = sb.po_item_id
JOIN PurchaseOrder po ON po.po_id = poi.po_id JOIN Supplier sup ON sup.supplier_id = po.supplier_id
GROUP BY sup.supplier_id HAVING SUM(w.quantity) > 0 ORDER BY wastage_pct DESC;

-- 3. Products where the ML model does NOT beat the seasonal-naive baseline (self-join)
SELECT g.product_id FROM ForecastAccuracyView g
JOIN ForecastAccuracyView n ON n.product_id = g.product_id AND n.model_name = 'seasonal_naive'
WHERE g.model_name = 'gbm' AND g.mae >= n.mae;

-- 4. Markdown candidates: batches expiring within 2 days holding more than forecast demand until expiry (subquery)
SELECT sv.batch_id, sv.product_name, sv.quantity_remaining, sv.expiry_date FROM StockView sv
WHERE sv.days_to_expiry BETWEEN 0 AND 2 AND sv.quantity_remaining >
  (SELECT COALESCE(SUM(f.predicted_qty),0) FROM DemandForecast f
   WHERE f.product_id = sv.product_id AND f.model_name = 'gbm'
     AND f.target_date BETWEEN CURDATE() AND sv.expiry_date);

-- 5. Suppliers whose food-safety licence expires within 30 days
SELECT name, license_valid_until FROM Supplier WHERE license_valid_until <= CURDATE() + INTERVAL 30 DAY;

-- 6. Does erratic demand drive wastage? Wastage cost as % of revenue, by XYZ class
SELECT pc.xyz_class, COUNT(*) AS products,
       ROUND(100 * SUM(pp.waste_cost) / NULLIF(SUM(pp.revenue),0), 1) AS waste_pct_of_revenue
FROM ProductClassView pc JOIN ProductProfitView pp ON pp.product_id = pc.product_id
GROUP BY pc.xyz_class ORDER BY pc.xyz_class;

-- 7. Class A products whose net margin is below the store average (subquery)
SELECT pp.product_name, pp.revenue, pp.net_profit, pp.net_margin_pct
FROM ProductProfitView pp JOIN ProductClassView pc ON pc.product_id = pp.product_id
WHERE pc.abc_class = 'A'
  AND pp.net_margin_pct < (SELECT 100 * SUM(net_profit) / NULLIF(SUM(revenue),0) FROM ProductProfitView)
ORDER BY pp.net_margin_pct;
```

---

## 6. NoSQL Component (MongoDB)

| Collection | Contents | Why not SQL |
|---|---|---|
| `market_prices` | Daily wholesale min/max/modal price per commodity per market (real Agmarknet data or a synthetic fallback) | External feed, variable fields, high volume |
| `forecast_runs` | Per training run: model name/version, features used, hyperparameters, per-product MAE/WAPE, baseline metrics | Different models carry different fields |
| `audit_log` | Who did what (receipts, sales, stock adjustments, approvals): actor name, action, timestamp | Append-only, high volume; replaces actor columns in SQL |

**Where the two stores depend on each other**
1. The forecast job reads sales history from SQL and mandi prices from Mongo as a feature. It writes predictions to SQL (`DemandForecast`) and run metadata to Mongo. `DemandForecast.run_ref` links the two.
2. The supplier price benchmark compares SQL `effective_cost` against the Mongo modal price. For example: "Supplier X pays 18% above the mandi rate for tomatoes." Neither store can answer that alone.

---

## 7. AI Component — Demand Forecasting + Replenishment

**Problem:** over-ordering perishables causes wastage; under-ordering causes lost sales. Today it is a gut-feel decision.

### 7.1 Pipeline
1. Pull daily sales per product from `DailyProductSalesView` and **fill missing days with 0** (the classic forecasting bug).
2. Add features: weekday, weekend flag, festival flag, lag 1/7/14, rolling means over 7 and 28 days, selling price, mandi price (from Mongo).
3. Train with a **time-based split and walk-forward validation**. Never shuffle.
4. Forecast the next 14 days per product. Write to `DemandForecast` and `forecast_runs`.
5. Run `GenerateReorderSuggestions`. The manager approves via `ApproveSuggestion`.

### 7.2 Models
- **Baselines:** seasonal naive (same weekday last week) and a moving average.
- **Main:** gradient boosting on the lag features (scikit-learn).
- Pick the best per product by backtest. Metrics: MAE and WAPE.

### 7.3 Replenishment logic (lives in SQL)
```
cover_days   = min(supplier lead time + review days, shelf life)
demand_cover = sum of forecast over cover_days
safety_stock = service_factor × MAE × √cover_days
service_factor = 2.0 (ABC class A), 1.6 (B), 1.0 (C)      -- from ProductClassView
need         = demand_cover + safety_stock − usable stock − already on order
order qty    = ceil(need / MOQ) × MOQ, only if need > 0
```
The class sets the service level: A about 95%, B about 90%, C about 80% (factor ≈ z × 1.25, since σ ≈ 1.25 × MAE). High-revenue products are protected from stock-outs; low-revenue ones carry less safety stock and so waste less. A product with no recent sales defaults to C.

### 7.4 The experiment that makes this credible
Replay the held-out period under two policies: a **fixed reorder-level policy** versus **forecast-driven suggestions**. Compare wastage (quantity and cost), stock-out days, and average stock held. Report it honestly, including the products where the ML model does not beat the baseline (sample query 3).

**Extension (same forecasts, one query):** near-expiry markdown candidates (sample query 4).

### 7.5 Limits to state upfront
- Synthetic sales prove the pipeline and the DB integration only. They cannot prove real accuracy, because the model learns your generator. Validating the forecasting code on real grocery data (Section 8) is an optional stretch; without it, claim only that the pipeline works.
- Slow movers have intermittent demand, so simple methods often win.
- New products have no history, so fall back to the category average.
- The human approval step stays.

---

## 8. Data

- **Store data (synthetic, generated by script).** A Python script with Faker and NumPy produces:
  - about 15–25 products across 4 categories (fruits, vegetables, leafy greens such as coriander, other edible items)
  - 5–8 suppliers with different price, lead time, quality and reliability
  - 6–12 months of daily sales with weekend peaks, a few festival spikes, price effects, noise and intermittent slow movers; skew revenue so a few products dominate (Pareto), or ABC comes out flat
  - batches created through the same procedures, so expiry and wastage stay consistent
  - one supplier with an expiring licence and one with an expired licence, to demo the trigger
- **Mandi prices (real).** The data.gov.in resource "Current Daily Price of Various Commodities from Various Markets (Mandi)", from Agmarknet, has daily min/max/modal wholesale prices. Access may need registration or an API request.
  - These are wholesale rates, so they suit the supplier-price benchmark directly. They are not shelf prices.
- **Forecast validation (real, optional stretch).** The Corporación Favorita grocery sales data on Kaggle has daily sales for 54 Ecuadorian stores, 2013–2017.
  - The original competition's item file carries a perishable flag. The newer "Store Sales – Time Series Forecasting" version is by product family, with promotions, holidays and oil price.
  - It is large, so subset a few perishable items and stores.
  - Use it only to test the forecasting code, not as store data.

---

## 9. Tech Stack, Software, Hardware

- **Backend:** Python with Flask or FastAPI.
- **Databases:** MySQL 8.0.13+ (triggers, events, expression defaults) and MongoDB Community with Compass.
- **Data/ML:** pandas, NumPy, scikit-learn.
- **Connectors:** SQLAlchemy or mysql-connector, plus PyMongo.
- **Seeding:** Faker.
- **Frontend:** plain HTML/JS (no React), with Chart.js for stock, wastage, forecast-vs-actual and the analysis charts (ABC–XYZ matrix, net profit by product). No login screen. Keep it lean.
- **Tools:** MySQL Workbench, draw.io or dbdiagram for the ER diagram, Postman, Git/GitHub with commits from both members, Jupyter for modelling.
- **Hardware:** any laptop with 8 GB+ RAM. No GPU or special hardware needed; everything runs locally with a small storage footprint.

---

## 10. Risks and Trim Order

- **Synthetic data realism.** Vary suppliers and demand properly, or every chart looks flat.
- **MySQL traps** (all handled above, but know them for the viva):
  - an empty `SELECT … INTO` trips the `NOT FOUND` cursor handler
  - a trigger cannot update its own table, so competing-record logic belongs in procedures
  - a trigger cannot modify a table that the firing statement is reading (error 1442), so the expiry job uses a cursor
  - the event scheduler is off by default
  - `ONLY_FULL_GROUP_BY` mode
- **Scope.** Already trimmed in this version: `Category` is an enum on `Product`; no `AppUser` table or login (roles via MySQL `CREATE ROLE`, actor trail in Mongo `audit_log`); Mongo `receipt_notes` dropped; baselines plus one ML model (no Holt-Winters, Prophet or XGBoost); no React; real-data validation optional. If time still gets tight, cut in this order:
  1. Drop the nightly event and log wastage manually.
  2. Simplify the supplier score to rejection rate only.
  3. Drop the near-expiry markdown query.
  4. Last resort: one product per PO (merge `PurchaseOrderItem` into `PurchaseOrder`). That gives 10 tables and simpler views, but purchasing loses its header/detail structure.
  - Do not cut `ReorderSuggestion`, `DemandForecast`, `WastageLog` or the two analysis views. They carry the project.
- **Don't let the model grow.** A simple model that beats the baseline honestly is better than a complex one that only looks good.
- **Both members must be able to explain** the SQL objects and the forecasting pipeline in the viva.

---

## 11. What the Project Does, in Short

The system runs a grocery store's supply chain for fruits, vegetables, leafy greens and other edible items. Staff order from licensed suppliers, receive and grade each delivery, and sell stock first-expired-first-out, while the database enforces the rules: no orders to suppliers with expired licences, no selling expired stock, and automatic wastage write-offs. It scores suppliers on quality, reliability and cost per usable unit, and shows which supplier's produce actually sells. An analysis layer classifies products by revenue and demand variability (ABC–XYZ), which sets how much safety stock each gets, and reports net profit per product after wastage and rejected goods. An ML model forecasts demand per product from sales history, market prices and calendar effects. Stored procedures turn those forecasts, current stock, supplier lead times and shelf life into reorder suggestions that a manager approves into purchase orders, aiming to cut wastage and stock-outs.
