-- =============================================================================
-- Grocery Inventory Management — MySQL Schema (Idempotent)
-- Sections 4.3 and 5 of PROJECT_SPEC.md
-- =============================================================================

DROP DATABASE IF EXISTS grocery_db;
CREATE DATABASE grocery_db;
USE grocery_db;

-- Enable event scheduler for nightly expiry job
SET GLOBAL event_scheduler = ON;

-- =============================================================================
-- TABLES (11)
-- =============================================================================

CREATE TABLE Supplier (
  supplier_id        INT AUTO_INCREMENT PRIMARY KEY,
  name               VARCHAR(100) NOT NULL,
  phone              VARCHAR(15),
  location           VARCHAR(150),
  license_no         VARCHAR(40),
  license_valid_until DATE NOT NULL,
  lead_time_days     INT NOT NULL DEFAULT 1,
  status             ENUM('ACTIVE','SUSPENDED') DEFAULT 'ACTIVE'
);

CREATE TABLE Product (
  product_id      INT AUTO_INCREMENT PRIMARY KEY,
  category        ENUM('Fruit','Vegetable','Leafy Green','Other Edible') NOT NULL,
  name            VARCHAR(100) UNIQUE NOT NULL,
  unit            ENUM('kg','bunch','piece','litre') NOT NULL,
  shelf_life_days INT NOT NULL,
  selling_price   DECIMAL(8,2) NOT NULL
);

CREATE TABLE SupplierProduct (
  supplier_id   INT NOT NULL,
  product_id    INT NOT NULL,
  agreed_price  DECIMAL(8,2) NOT NULL,
  min_order_qty DECIMAL(8,2) NOT NULL DEFAULT 1,
  PRIMARY KEY (supplier_id, product_id),
  FOREIGN KEY (supplier_id) REFERENCES Supplier(supplier_id),
  FOREIGN KEY (product_id)  REFERENCES Product(product_id)
);

CREATE TABLE PurchaseOrder (
  po_id         INT AUTO_INCREMENT PRIMARY KEY,
  supplier_id   INT NOT NULL,
  order_date    DATE NOT NULL DEFAULT (CURRENT_DATE),
  expected_date DATE NOT NULL,
  status        ENUM('DRAFT','SENT','PARTIALLY_RECEIVED','RECEIVED','CANCELLED') DEFAULT 'DRAFT',
  FOREIGN KEY (supplier_id) REFERENCES Supplier(supplier_id)
);

CREATE TABLE PurchaseOrderItem (
  po_item_id        INT AUTO_INCREMENT PRIMARY KEY,
  po_id             INT NOT NULL,
  product_id        INT NOT NULL,
  quantity_ordered  DECIMAL(10,2) NOT NULL,
  quantity_received DECIMAL(10,2) NOT NULL DEFAULT 0,
  unit_price        DECIMAL(8,2) NOT NULL,
  UNIQUE (po_id, product_id),
  FOREIGN KEY (po_id)      REFERENCES PurchaseOrder(po_id),
  FOREIGN KEY (product_id) REFERENCES Product(product_id)
);

CREATE TABLE StockBatch (
  batch_id           INT AUTO_INCREMENT PRIMARY KEY,
  po_item_id         INT NOT NULL,
  received_on        DATE NOT NULL,
  expiry_date        DATE,
  quantity_received  DECIMAL(10,2) NOT NULL,
  quantity_rejected  DECIMAL(10,2) NOT NULL DEFAULT 0,
  quantity_remaining DECIMAL(10,2),
  unit_cost          DECIMAL(8,2) NOT NULL,
  quality_grade      ENUM('A','B','C') NOT NULL,
  FOREIGN KEY (po_item_id) REFERENCES PurchaseOrderItem(po_item_id)
);

CREATE TABLE Sale (
  sale_id      INT AUTO_INCREMENT PRIMARY KEY,
  sold_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  payment_mode ENUM('CASH','UPI','CARD') NOT NULL
);

CREATE TABLE SaleItem (
  sale_item_id INT AUTO_INCREMENT PRIMARY KEY,
  sale_id      INT NOT NULL,
  batch_id     INT NOT NULL,
  quantity     DECIMAL(10,2) NOT NULL,
  unit_price   DECIMAL(8,2) NOT NULL,
  FOREIGN KEY (sale_id)  REFERENCES Sale(sale_id),
  FOREIGN KEY (batch_id) REFERENCES StockBatch(batch_id)
);

CREATE TABLE WastageLog (
  wastage_id INT AUTO_INCREMENT PRIMARY KEY,
  batch_id   INT NOT NULL,
  quantity   DECIMAL(10,2) NOT NULL,
  reason     ENUM('EXPIRED','SPOILED','DAMAGED') NOT NULL,
  logged_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (batch_id) REFERENCES StockBatch(batch_id)
);

CREATE TABLE DemandForecast (
  forecast_id   INT AUTO_INCREMENT PRIMARY KEY,
  product_id    INT NOT NULL,
  target_date   DATE NOT NULL,
  predicted_qty DECIMAL(10,2) NOT NULL,
  model_name    VARCHAR(40) NOT NULL,
  run_ref       VARCHAR(50) NOT NULL,
  generated_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  UNIQUE (product_id, target_date, model_name, run_ref),
  FOREIGN KEY (product_id) REFERENCES Product(product_id)
);

CREATE TABLE ReorderSuggestion (
  suggestion_id     INT AUTO_INCREMENT PRIMARY KEY,
  product_id        INT NOT NULL,
  supplier_id       INT NOT NULL,
  suggested_qty     DECIMAL(10,2) NOT NULL,
  forecast_cover_qty DECIMAL(10,2),
  usable_stock      DECIMAL(10,2),
  status            ENUM('PENDING','APPROVED','REJECTED') DEFAULT 'PENDING',
  created_at        TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  decided_at        TIMESTAMP NULL,
  po_id             INT,
  FOREIGN KEY (product_id)  REFERENCES Product(product_id),
  FOREIGN KEY (supplier_id) REFERENCES Supplier(supplier_id),
  FOREIGN KEY (po_id)       REFERENCES PurchaseOrder(po_id)
);


-- =============================================================================
-- TRIGGERS (7)
-- =============================================================================

DELIMITER //

-- 1. Batch init: remaining = accepted qty; expiry = received_on + shelf life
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

-- 2. Receipt updates PO item qty_received + PO status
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

-- 3. No POs to suppliers with expired or suspended licence
CREATE TRIGGER trg_po_license_check BEFORE INSERT ON PurchaseOrder FOR EACH ROW
BEGIN
  DECLARE v_valid DATE;
  DECLARE v_status VARCHAR(10);
  SELECT license_valid_until, status INTO v_valid, v_status
  FROM Supplier WHERE supplier_id = NEW.supplier_id;
  IF v_valid < CURDATE() OR v_status = 'SUSPENDED' THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Supplier licence expired or supplier suspended';
  END IF;
END//

-- 4. Guard: refuse to sell expired or insufficient stock
CREATE TRIGGER trg_saleitem_guard BEFORE INSERT ON SaleItem FOR EACH ROW
BEGIN
  DECLARE v_rem DECIMAL(10,2);
  DECLARE v_exp DATE;
  SELECT quantity_remaining, expiry_date INTO v_rem, v_exp
  FROM StockBatch WHERE batch_id = NEW.batch_id FOR UPDATE;
  IF v_exp < CURDATE() THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Batch expired';
  END IF;
  IF v_rem < NEW.quantity THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Insufficient batch quantity';
  END IF;
END//

-- 5. Deduct stock after sale item insert
CREATE TRIGGER trg_saleitem_deduct AFTER INSERT ON SaleItem FOR EACH ROW
  UPDATE StockBatch SET quantity_remaining = quantity_remaining - NEW.quantity
  WHERE batch_id = NEW.batch_id//

-- 6. Guard: refuse wastage that exceeds quantity_remaining
CREATE TRIGGER trg_wastage_guard BEFORE INSERT ON WastageLog FOR EACH ROW
BEGIN
  DECLARE v_rem DECIMAL(10,2);
  SELECT quantity_remaining INTO v_rem
  FROM StockBatch WHERE batch_id = NEW.batch_id FOR UPDATE;
  IF NEW.quantity > v_rem THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Wastage quantity exceeds remaining stock';
  END IF;
END//

-- 7. Deduct stock after wastage log insert
CREATE TRIGGER trg_wastage_deduct AFTER INSERT ON WastageLog FOR EACH ROW
  UPDATE StockBatch SET quantity_remaining = quantity_remaining - NEW.quantity
  WHERE batch_id = NEW.batch_id//

DELIMITER ;


-- =============================================================================
-- FUNCTIONS (2)
-- =============================================================================

DELIMITER //

CREATE FUNCTION usable_stock(p_product_id INT) RETURNS DECIMAL(10,2)
READS SQL DATA
BEGIN
  DECLARE v DECIMAL(10,2);
  SELECT COALESCE(SUM(sb.quantity_remaining), 0) INTO v
  FROM StockBatch sb
  JOIN PurchaseOrderItem poi ON poi.po_item_id = sb.po_item_id
  WHERE poi.product_id = p_product_id AND sb.expiry_date >= CURDATE();
  RETURN v;
END//

CREATE FUNCTION on_order_qty(p_product_id INT) RETURNS DECIMAL(10,2)
READS SQL DATA
BEGIN
  DECLARE v DECIMAL(10,2);
  SELECT COALESCE(SUM(poi.quantity_ordered - poi.quantity_received), 0) INTO v
  FROM PurchaseOrderItem poi
  JOIN PurchaseOrder po ON po.po_id = poi.po_id
  WHERE poi.product_id = p_product_id
    AND po.status IN ('SENT','PARTIALLY_RECEIVED');
  RETURN v;
END//

DELIMITER ;


-- =============================================================================
-- STORED PROCEDURES (4)
-- =============================================================================

DELIMITER //

-- ---------- Procedure 1: FEFO sale line ----------
CREATE PROCEDURE SellProduct(
  IN p_sale_id   INT,
  IN p_product_id INT,
  IN p_qty       DECIMAL(10,2),
  IN p_price     DECIMAL(8,2)
)
BEGIN
  DECLARE v_needed DECIMAL(10,2) DEFAULT p_qty;
  DECLARE v_batch  INT;
  DECLARE v_avail  DECIMAL(10,2);
  DECLARE v_take   DECIMAL(10,2);
  DECLARE v_done   BOOLEAN DEFAULT FALSE;
  DECLARE cur CURSOR FOR
    SELECT sb.batch_id, sb.quantity_remaining
    FROM StockBatch sb
    JOIN PurchaseOrderItem poi ON poi.po_item_id = sb.po_item_id
    WHERE poi.product_id = p_product_id
      AND sb.quantity_remaining > 0
      AND sb.expiry_date >= CURDATE()
    ORDER BY sb.expiry_date, sb.batch_id;
  DECLARE CONTINUE HANDLER FOR NOT FOUND SET v_done = TRUE;

  OPEN cur;
  alloc: LOOP
    FETCH cur INTO v_batch, v_avail;
    IF v_done OR v_needed <= 0 THEN LEAVE alloc; END IF;
    SET v_take = LEAST(v_needed, v_avail);
    INSERT INTO SaleItem (sale_id, batch_id, quantity, unit_price)
    VALUES (p_sale_id, v_batch, v_take, p_price);
    SET v_needed = v_needed - v_take;
  END LOOP;
  CLOSE cur;
  IF v_needed > 0 THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Insufficient stock';
  END IF;
END//


-- ---------- Procedure 2: forecast → reorder suggestions ----------
CREATE PROCEDURE GenerateReorderSuggestions(
  IN p_model       VARCHAR(40),
  IN p_review_days INT
)
BEGIN
  DECLARE v_done    BOOLEAN DEFAULT FALSE;
  DECLARE v_pid     INT;
  DECLARE v_shelf   INT;
  DECLARE v_sup     INT;
  DECLARE v_lead    INT;
  DECLARE v_moq     DECIMAL(8,2);
  DECLARE v_cover   INT;
  DECLARE v_demand  DECIMAL(10,2);
  DECLARE v_mae     DECIMAL(10,2);
  DECLARE v_safety  DECIMAL(10,2);
  DECLARE v_need    DECIMAL(10,2);
  DECLARE v_abc     CHAR(1);
  DECLARE v_factor  DECIMAL(3,1);
  DECLARE v_run_ref VARCHAR(50);
  DECLARE cur CURSOR FOR SELECT product_id, shelf_life_days FROM Product;
  DECLARE CONTINUE HANDLER FOR NOT FOUND SET v_done = TRUE;

  OPEN cur;
  read_loop: LOOP
    FETCH cur INTO v_pid, v_shelf;
    IF v_done THEN LEAVE read_loop; END IF;

    -- Best eligible supplier by score, then cost
    SET v_sup = NULL;
    SELECT sc.supplier_id, s.lead_time_days, sp.min_order_qty
      INTO v_sup, v_lead, v_moq
    FROM SupplierScoreView sc
    JOIN Supplier s  ON s.supplier_id = sc.supplier_id
    JOIN SupplierProduct sp ON sp.supplier_id = sc.supplier_id
                            AND sp.product_id = sc.product_id
    WHERE sc.product_id = v_pid
      AND s.status = 'ACTIVE'
      AND s.license_valid_until >= CURDATE()
    ORDER BY sc.score DESC, sc.effective_cost ASC
    LIMIT 1;
    SET v_done = FALSE;   -- reset: empty SELECT...INTO trips NOT FOUND handler
    IF v_sup IS NULL THEN ITERATE read_loop; END IF;

    SET v_cover = LEAST(v_lead + p_review_days, v_shelf);

    -- Fetch latest run_ref for this product+model (avoids 1-second boundary bug)
    SET v_run_ref = NULL;
    SELECT run_ref INTO v_run_ref
    FROM DemandForecast
    WHERE product_id = v_pid AND model_name = p_model
    ORDER BY generated_at DESC
    LIMIT 1;
    SET v_done = FALSE;   -- reset again after SELECT...INTO

    SELECT COALESCE(SUM(predicted_qty), 0) INTO v_demand
    FROM DemandForecast
    WHERE product_id = v_pid
      AND model_name = p_model
      AND run_ref = v_run_ref
      AND target_date BETWEEN CURDATE()
                          AND DATE_ADD(CURDATE(), INTERVAL (v_cover - 1) DAY);
    SET v_done = FALSE;

    SELECT COALESCE(MAX(mae), 0) INTO v_mae
    FROM ForecastAccuracyView
    WHERE product_id = v_pid AND model_name = p_model;
    SET v_done = FALSE;

    SELECT COALESCE(MAX(abc_class), 'C') INTO v_abc
    FROM ProductClassView
    WHERE product_id = v_pid;
    SET v_done = FALSE;

    SET v_factor = CASE v_abc
      WHEN 'A' THEN 2.0
      WHEN 'B' THEN 1.6
      ELSE 1.0
    END;
    SET v_safety = v_factor * v_mae * SQRT(v_cover);

    SET v_need = v_demand + v_safety - usable_stock(v_pid) - on_order_qty(v_pid);
    DELETE FROM ReorderSuggestion WHERE product_id = v_pid AND status = 'PENDING';
    IF v_need > 0 THEN
      SET v_need = CEIL(v_need / v_moq) * v_moq;
      INSERT INTO ReorderSuggestion
        (product_id, supplier_id, suggested_qty, forecast_cover_qty, usable_stock)
      VALUES (v_pid, v_sup, v_need, v_demand, usable_stock(v_pid));
    END IF;
  END LOOP;
  CLOSE cur;
END//


-- ---------- Procedure 3: approve suggestion → PO ----------
CREATE PROCEDURE ApproveSuggestion(IN p_sid INT)
BEGIN
  DECLARE v_prod   INT;
  DECLARE v_sup    INT;
  DECLARE v_qty    DECIMAL(10,2);
  DECLARE v_status VARCHAR(10);
  DECLARE v_lead   INT;
  DECLARE v_price  DECIMAL(8,2);
  DECLARE v_po     INT;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;

  START TRANSACTION;
    SELECT product_id, supplier_id, suggested_qty, status
      INTO v_prod, v_sup, v_qty, v_status
    FROM ReorderSuggestion WHERE suggestion_id = p_sid FOR UPDATE;
    IF v_status <> 'PENDING' THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Already decided';
    END IF;

    SELECT lead_time_days INTO v_lead
    FROM Supplier WHERE supplier_id = v_sup;
    SELECT agreed_price INTO v_price
    FROM SupplierProduct WHERE supplier_id = v_sup AND product_id = v_prod;

    INSERT INTO PurchaseOrder (supplier_id, expected_date, status)
    VALUES (v_sup, DATE_ADD(CURDATE(), INTERVAL v_lead DAY), 'SENT');
    SET v_po = LAST_INSERT_ID();

    INSERT INTO PurchaseOrderItem (po_id, product_id, quantity_ordered, unit_price)
    VALUES (v_po, v_prod, v_qty, v_price);

    UPDATE ReorderSuggestion
       SET status = 'APPROVED', decided_at = NOW(), po_id = v_po
     WHERE suggestion_id = p_sid;
  COMMIT;
END//


-- ---------- Procedure 4: expire batches (cursor to avoid error 1442) ----------
CREATE PROCEDURE ExpireBatches()
BEGIN
  DECLARE v_done  BOOLEAN DEFAULT FALSE;
  DECLARE v_batch INT;
  DECLARE v_qty   DECIMAL(10,2);
  DECLARE cur CURSOR FOR
    SELECT batch_id, quantity_remaining FROM StockBatch
    WHERE expiry_date < CURDATE() AND quantity_remaining > 0;
  DECLARE CONTINUE HANDLER FOR NOT FOUND SET v_done = TRUE;

  OPEN cur;
  expire_loop: LOOP
    FETCH cur INTO v_batch, v_qty;
    IF v_done THEN LEAVE expire_loop; END IF;
    INSERT INTO WastageLog (batch_id, quantity, reason)
    VALUES (v_batch, v_qty, 'EXPIRED');
  END LOOP;
  CLOSE cur;
END//

DELIMITER ;


-- =============================================================================
-- SCHEDULED EVENT
-- =============================================================================

DELIMITER //

CREATE EVENT ev_expire_batches
  ON SCHEDULE EVERY 1 DAY
  STARTS CURRENT_TIMESTAMP + INTERVAL 1 DAY
  DO CALL ExpireBatches()//

DELIMITER ;


-- =============================================================================
-- VIEWS (7)
-- =============================================================================

CREATE VIEW SaleDetailView AS
SELECT si.sale_id, s.sold_at, si.batch_id,
       p.product_id, p.name AS product_name, p.category,
       po.supplier_id, sup.name AS supplier_name,
       si.quantity, si.unit_price,
       si.quantity * si.unit_price AS line_total
FROM SaleItem si
JOIN Sale s           ON s.sale_id = si.sale_id
JOIN StockBatch sb    ON sb.batch_id = si.batch_id
JOIN PurchaseOrderItem poi ON poi.po_item_id = sb.po_item_id
JOIN PurchaseOrder po ON po.po_id = poi.po_id
JOIN Supplier sup     ON sup.supplier_id = po.supplier_id
JOIN Product p        ON p.product_id = poi.product_id;

CREATE VIEW StockView AS
SELECT sb.batch_id, p.product_id, p.name AS product_name,
       po.supplier_id, sb.received_on, sb.expiry_date,
       DATEDIFF(sb.expiry_date, CURDATE()) AS days_to_expiry,
       sb.quantity_remaining, sb.quality_grade
FROM StockBatch sb
JOIN PurchaseOrderItem poi ON poi.po_item_id = sb.po_item_id
JOIN PurchaseOrder po      ON po.po_id = poi.po_id
JOIN Product p             ON p.product_id = poi.product_id;

CREATE VIEW DailyProductSalesView AS
SELECT product_id, DATE(sold_at) AS sale_date,
       SUM(quantity) AS qty_sold, SUM(line_total) AS revenue
FROM SaleDetailView
GROUP BY product_id, DATE(sold_at);

CREATE VIEW SupplierScoreView AS
SELECT po.supplier_id, poi.product_id,
  AVG(sb.quality_grade = 'A') AS pct_grade_a,
  SUM(sb.quantity_rejected)
    / NULLIF(SUM(sb.quantity_received + sb.quantity_rejected), 0) AS rejection_rate,
  AVG(sb.received_on <= po.expected_date) AS on_time_rate,
  SUM(sb.unit_cost * (sb.quantity_received + sb.quantity_rejected))
    / NULLIF(SUM(sb.quantity_received), 0) AS effective_cost,
  ROUND(100 * (
    0.40 * AVG(sb.quality_grade = 'A')
  + 0.30 * (1 - COALESCE(
      SUM(sb.quantity_rejected)
        / NULLIF(SUM(sb.quantity_received + sb.quantity_rejected), 0), 0))
  + 0.30 * AVG(sb.received_on <= po.expected_date)
  ), 1) AS score
FROM PurchaseOrder po
JOIN PurchaseOrderItem poi ON poi.po_id = po.po_id
JOIN StockBatch sb         ON sb.po_item_id = poi.po_item_id
GROUP BY po.supplier_id, poi.product_id;

CREATE VIEW ForecastAccuracyView AS
SELECT f.product_id, f.model_name,
       AVG(ABS(f.predicted_qty - COALESCE(a.qty_sold, 0))) AS mae,
       SUM(ABS(f.predicted_qty - COALESCE(a.qty_sold, 0)))
         / NULLIF(SUM(COALESCE(a.qty_sold, 0)), 0) AS wape
FROM DemandForecast f
LEFT JOIN DailyProductSalesView a
  ON a.product_id = f.product_id AND a.sale_date = f.target_date
WHERE f.target_date < CURDATE()
GROUP BY f.product_id, f.model_name;

-- ABC by revenue share, XYZ by demand variability (last 90 days)
CREATE VIEW ProductClassView AS
WITH rev AS (
  SELECT product_id, SUM(revenue) AS revenue
  FROM DailyProductSalesView
  WHERE sale_date >= CURDATE() - INTERVAL 90 DAY
  GROUP BY product_id
),
abc AS (
  SELECT product_id, revenue,
    (SUM(revenue) OVER (ORDER BY revenue DESC, product_id) - revenue)
      / SUM(revenue) OVER () AS prev_share
  FROM rev
),
xyz AS (
  SELECT product_id,
    SQRT(GREATEST(
      SUM(qty_sold * qty_sold) / 90 - POW(SUM(qty_sold) / 90, 2), 0
    )) / NULLIF(SUM(qty_sold) / 90, 0) AS cv
  FROM DailyProductSalesView
  WHERE sale_date >= CURDATE() - INTERVAL 90 DAY
  GROUP BY product_id
)
SELECT a.product_id, a.revenue,
  CASE WHEN a.prev_share < 0.80 THEN 'A'
       WHEN a.prev_share < 0.95 THEN 'B'
       ELSE 'C' END AS abc_class,
  x.cv,
  CASE WHEN x.cv < 0.5 THEN 'X'
       WHEN x.cv < 1.0 THEN 'Y'
       ELSE 'Z' END AS xyz_class
FROM abc a
JOIN xyz x ON x.product_id = a.product_id;

-- Net profit per product after wastage and rejected goods
CREATE VIEW ProductProfitView AS
WITH s AS (
  SELECT poi.product_id,
         SUM(si.quantity * si.unit_price) AS revenue,
         SUM(si.quantity * sb.unit_cost) AS cogs
  FROM SaleItem si
  JOIN StockBatch sb ON sb.batch_id = si.batch_id
  JOIN PurchaseOrderItem poi ON poi.po_item_id = sb.po_item_id
  GROUP BY poi.product_id
),
w AS (
  SELECT poi.product_id,
         SUM(wl.quantity * sb.unit_cost) AS waste_cost
  FROM WastageLog wl
  JOIN StockBatch sb ON sb.batch_id = wl.batch_id
  JOIN PurchaseOrderItem poi ON poi.po_item_id = sb.po_item_id
  GROUP BY poi.product_id
),
r AS (
  SELECT poi.product_id,
         SUM(sb.quantity_rejected * sb.unit_cost) AS reject_cost
  FROM StockBatch sb
  JOIN PurchaseOrderItem poi ON poi.po_item_id = sb.po_item_id
  GROUP BY poi.product_id
),
t AS (
  SELECT p.product_id, p.name AS product_name, p.category,
         COALESCE(s.revenue, 0)     AS revenue,
         COALESCE(s.cogs, 0)        AS cogs,
         COALESCE(w.waste_cost, 0)  AS waste_cost,
         COALESCE(r.reject_cost, 0) AS reject_cost
  FROM Product p
  LEFT JOIN s ON s.product_id = p.product_id
  LEFT JOIN w ON w.product_id = p.product_id
  LEFT JOIN r ON r.product_id = p.product_id
)
SELECT t.*,
       t.revenue - t.cogs - t.waste_cost - t.reject_cost AS net_profit,
       ROUND(100 * (t.revenue - t.cogs - t.waste_cost - t.reject_cost)
             / NULLIF(t.revenue, 0), 1) AS net_margin_pct
FROM t;


-- =============================================================================
-- INDEXES (Section 5.8)
-- =============================================================================

CREATE INDEX idx_stockbatch_expiry_remaining ON StockBatch (expiry_date, quantity_remaining);
CREATE INDEX idx_stockbatch_po_item          ON StockBatch (po_item_id);
CREATE INDEX idx_poi_product                 ON PurchaseOrderItem (product_id);
CREATE INDEX idx_poi_po                      ON PurchaseOrderItem (po_id);
CREATE INDEX idx_saleitem_batch              ON SaleItem (batch_id);
CREATE INDEX idx_saleitem_sale               ON SaleItem (sale_id);
CREATE INDEX idx_sale_sold_at                ON Sale (sold_at);
CREATE INDEX idx_forecast_product_date       ON DemandForecast (product_id, target_date);
CREATE INDEX idx_reorder_status              ON ReorderSuggestion (status);
CREATE INDEX idx_wastage_batch               ON WastageLog (batch_id);


-- =============================================================================
-- ROLES & GRANTS
-- =============================================================================

CREATE ROLE IF NOT EXISTS 'OWNER', 'MANAGER', 'STAFF';

-- OWNER: full privileges on grocery_db
GRANT ALL PRIVILEGES ON grocery_db.* TO 'OWNER';

-- MANAGER: read/write on all tables + execute procedures/functions
GRANT SELECT, INSERT, UPDATE, DELETE ON grocery_db.* TO 'MANAGER';
GRANT EXECUTE ON PROCEDURE grocery_db.SellProduct                 TO 'MANAGER';
GRANT EXECUTE ON PROCEDURE grocery_db.GenerateReorderSuggestions  TO 'MANAGER';
GRANT EXECUTE ON PROCEDURE grocery_db.ApproveSuggestion           TO 'MANAGER';
GRANT EXECUTE ON PROCEDURE grocery_db.ExpireBatches               TO 'MANAGER';
GRANT EXECUTE ON FUNCTION  grocery_db.usable_stock                TO 'MANAGER';
GRANT EXECUTE ON FUNCTION  grocery_db.on_order_qty                TO 'MANAGER';

-- STAFF: read most tables, insert sales, execute SellProduct
GRANT SELECT ON grocery_db.Supplier          TO 'STAFF';
GRANT SELECT ON grocery_db.Product           TO 'STAFF';
GRANT SELECT ON grocery_db.SupplierProduct   TO 'STAFF';
GRANT SELECT ON grocery_db.StockBatch        TO 'STAFF';
GRANT SELECT ON grocery_db.PurchaseOrder     TO 'STAFF';
GRANT SELECT ON grocery_db.PurchaseOrderItem TO 'STAFF';
GRANT SELECT, INSERT ON grocery_db.Sale      TO 'STAFF';
GRANT SELECT, INSERT ON grocery_db.SaleItem  TO 'STAFF';
GRANT SELECT ON grocery_db.SaleDetailView    TO 'STAFF';
GRANT SELECT ON grocery_db.StockView         TO 'STAFF';
GRANT EXECUTE ON PROCEDURE grocery_db.SellProduct TO 'STAFF';
GRANT EXECUTE ON FUNCTION  grocery_db.usable_stock TO 'STAFF';
GRANT EXECUTE ON FUNCTION  grocery_db.on_order_qty TO 'STAFF';
