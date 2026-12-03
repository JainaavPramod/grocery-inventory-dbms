# MySQL Indexing & EXPLAIN Benchmark Report

Generated on: `2026-12-04 00:12:51` against `grocery_db` (live seeded dataset).

## 1. Methodology (Avoiding InnoDB Error 1553)

In MySQL InnoDB, secondary indexes created implicitly to back `FOREIGN KEY` constraints cannot be dropped via `DROP INDEX` without first dropping the foreign keys (**Error 1553**). To benchmark a true unindexed baseline without mutating `grocery_db`:

1. Created a temporary schema `grocery_explain_tmp` with identical table structures keeping **only `PRIMARY KEY`s** (no secondary or FK-backed indexes).
2. Copied all live rows from `grocery_db` into `grocery_explain_tmp` and ran `ANALYZE TABLE` on both schemas.
3. Executed `EXPLAIN` and `EXPLAIN ANALYZE` on both `grocery_explain_tmp` (**BEFORE**) and `grocery_db` (**AFTER**).
4. Dropped `grocery_explain_tmp` immediately after capturing measurements.

### Dataset Row Counts

| Table | Rows |
| --- | ---: |
| `Supplier` | 6 |
| `Product` | 20 |
| `PurchaseOrder` | 1,525 |
| `PurchaseOrderItem` | 1,525 |
| `StockBatch` | 1,514 |
| `Sale` | 4,124 |
| `SaleItem` | 13,454 |

### Secondary Indexes Present in `grocery_db` (from `db/schema.sql`)

- `StockBatch`: `idx_stockbatch_expiry_remaining (expiry_date, quantity_remaining)`, `idx_stockbatch_po_item (po_item_id)`
- `PurchaseOrderItem`: `idx_poi_product (product_id)`, `idx_poi_po (po_id)`
- `SaleItem`: `idx_saleitem_batch (batch_id)`, `idx_saleitem_sale (sale_id)`
- `Sale`: `idx_sale_sold_at (sold_at)`
- `DemandForecast`: `idx_forecast_product_date (product_id, target_date)`
- `ReorderSuggestion`: `idx_reorder_status (status)`
- `WastageLog`: `idx_wastage_batch (batch_id)`

---

## 2. Before vs. After `EXPLAIN` & `EXPLAIN ANALYZE` Results

### Q1: DailyProductSalesView Full Aggregation (180-Day Sales History)

Full daily sales aggregation equivalent to `DailyProductSalesView` (`ml/forecast_pipeline.py` input).

```sql
SELECT poi.product_id, DATE(s.sold_at) AS sale_date,
       SUM(si.quantity) AS qty_sold,
       SUM(si.quantity * si.unit_price) AS revenue
FROM SaleItem si
JOIN Sale s                ON s.sale_id = si.sale_id
JOIN StockBatch sb         ON sb.batch_id = si.batch_id
JOIN PurchaseOrderItem poi ON poi.po_item_id = sb.po_item_id
JOIN PurchaseOrder po      ON po.po_id = poi.po_id
JOIN Supplier sup          ON sup.supplier_id = po.supplier_id
JOIN Product p             ON p.product_id = poi.product_id
GROUP BY poi.product_id, DATE(s.sold_at)
```

#### BEFORE (Unindexed `grocery_explain_tmp` — No Secondary / FK Indexes)

| id | select_type | table | type | possible_keys | key | key_len | ref | rows | filtered | Extra |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | SIMPLE | si | ALL | NULL | NULL | NULL | NULL | 13476 | 100.0 | Using temporary |
| 1 | SIMPLE | sb | eq_ref | PRIMARY | PRIMARY | 4 | grocery_explain_tmp.si.batch_id | 1 | 100.0 | NULL |
| 1 | SIMPLE | poi | eq_ref | PRIMARY | PRIMARY | 4 | grocery_explain_tmp.sb.po_item_id | 1 | 100.0 | NULL |
| 1 | SIMPLE | po | eq_ref | PRIMARY | PRIMARY | 4 | grocery_explain_tmp.poi.po_id | 1 | 100.0 | NULL |
| 1 | SIMPLE | sup | eq_ref | PRIMARY | PRIMARY | 4 | grocery_explain_tmp.po.supplier_id | 1 | 100.0 | Using index |
| 1 | SIMPLE | p | eq_ref | PRIMARY | PRIMARY | 4 | grocery_explain_tmp.poi.product_id | 1 | 100.0 | Using index |
| 1 | SIMPLE | s | eq_ref | PRIMARY | PRIMARY | 4 | grocery_explain_tmp.si.sale_id | 1 | 100.0 | NULL |

<details><summary>EXPLAIN ANALYZE (BEFORE)</summary>

```text
-> Table scan on <temporary>  (actual time=50.4..50.5 rows=2743 loops=1)
    -> Aggregate using temporary table  (actual time=50.4..50.4 rows=2743 loops=1)
        -> Nested loop inner join  (cost=29671 rows=13476) (actual time=0.151..45.2 rows=13454 loops=1)
            -> Nested loop inner join  (cost=24955 rows=13476) (actual time=0.149..40.9 rows=13454 loops=1)
                -> Nested loop inner join  (cost=20238 rows=13476) (actual time=0.148..34.4 rows=13454 loops=1)
                    -> Nested loop inner join  (cost=15522 rows=13476) (actual time=0.146..28.7 rows=13454 loops=1)
                        -> Nested loop inner join  (cost=10805 rows=13476) (actual time=0.144..20.2 rows=13454 loops=1)
                            -> Nested loop inner join  (cost=6088 rows=13476) (actual time=0.142..11.3 rows=13454 loops=1)
                                -> Table scan on si  (cost=1372 rows=13476) (actual time=0.138..2.12 rows=13454 loops=1)
                                -> Single-row index lookup on sb using PRIMARY (batch_id = si.batch_id)  (cost=0.25 rows=1) (actual time=581e-6..598e-6 rows=1 loops=13454)
                            -> Single-row index lookup on poi using PRIMARY (po_item_id = sb.po_item_id)  (cost=0.25 rows=1) (actual time=559e-6..577e-6 rows=1 loops=13454)
                        -> Single-row index lookup on po using PRIMARY (po_id = poi.po_id)  (cost=0.25 rows=1) (actual time=529e-6..547e-6 rows=1 loops=13454)
                    -> Single-row covering index lookup on sup using PRIMARY (supplier_id = po.supplier_id)  (cost=0.25 rows=1) (actual time=325e-6..343e-6 rows=1 loops=13454)
                -> Single-row covering index lookup on p using PRIMARY (product_id = poi.product_id)  (cost=0.25 rows=1) (actual time=378e-6..396e-6 rows=1 loops=13454)
            -> Single-row index lookup on s using PRIMARY (sale_id = si.sale_id)  (cost=0.25 rows=1) (actual time=218e-6..236e-6 rows=1 loops=13454)

```

</details>

#### AFTER (Indexed `grocery_db` — Secondary Indexes Applied)

| id | select_type | table | type | possible_keys | key | key_len | ref | rows | filtered | Extra |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | SIMPLE | p | index | PRIMARY | name | 402 | NULL | 20 | 100.0 | Using index; Using temporary |
| 1 | SIMPLE | poi | ref | PRIMARY,po_id,idx_poi_product,idx_poi_po | idx_poi_product | 4 | grocery_db.p.product_id | 76 | 100.0 | NULL |
| 1 | SIMPLE | sb | ref | PRIMARY,idx_stockbatch_po_item | idx_stockbatch_po_item | 4 | grocery_db.poi.po_item_id | 1 | 100.0 | Using index |
| 1 | SIMPLE | po | eq_ref | PRIMARY,supplier_id | PRIMARY | 4 | grocery_db.poi.po_id | 1 | 100.0 | NULL |
| 1 | SIMPLE | sup | eq_ref | PRIMARY | PRIMARY | 4 | grocery_db.po.supplier_id | 1 | 100.0 | Using index |
| 1 | SIMPLE | si | ref | idx_saleitem_batch,idx_saleitem_sale | idx_saleitem_batch | 4 | grocery_db.sb.batch_id | 8 | 100.0 | NULL |
| 1 | SIMPLE | s | eq_ref | PRIMARY | PRIMARY | 4 | grocery_db.si.sale_id | 1 | 100.0 | NULL |

<details><summary>EXPLAIN ANALYZE (AFTER)</summary>

```text
-> Table scan on <temporary>  (actual time=27.3..27.4 rows=2743 loops=1)
    -> Aggregate using temporary table  (actual time=27.3..27.3 rows=2743 loops=1)
        -> Nested loop inner join  (cost=11354 rows=13583) (actual time=0.0647..22.3 rows=13454 loops=1)
            -> Nested loop inner join  (cost=6600 rows=13583) (actual time=0.062..13.8 rows=13454 loops=1)
                -> Nested loop inner join  (cost=1846 rows=1525) (actual time=0.0523..3.84 rows=1514 loops=1)
                    -> Nested loop inner join  (cost=1312 rows=1525) (actual time=0.0505..3.32 rows=1514 loops=1)
                        -> Nested loop inner join  (cost=778 rows=1525) (actual time=0.048..2.22 rows=1514 loops=1)
                            -> Nested loop inner join  (cost=245 rows=1525) (actual time=0.0449..0.931 rows=1525 loops=1)
                                -> Covering index scan on p using name  (cost=2.25 rows=20) (actual time=0.00508..0.00871 rows=20 loops=1)
                                -> Index lookup on poi using idx_poi_product (product_id = p.product_id)  (cost=4.88 rows=76.2) (actual time=0.0332..0.0436 rows=76.2 loops=20)
                            -> Covering index lookup on sb using idx_stockbatch_po_item (po_item_id = poi.po_item_id)  (cost=0.25 rows=1) (actual time=587e-6..761e-6 rows=0.993 loops=1525)
                        -> Single-row index lookup on po using PRIMARY (po_id = poi.po_id)  (cost=0.25 rows=1) (actual time=617e-6..633e-6 rows=1 loops=1514)
                    -> Single-row covering index lookup on sup using PRIMARY (supplier_id = po.supplier_id)  (cost=0.25 rows=1) (actual time=243e-6..263e-6 rows=1 loops=1514)
                -> Index lookup on si using idx_saleitem_batch (batch_id = sb.batch_id)  (cost=2.23 rows=8.91) (actual time=0.00414..0.00621 rows=8.89 loops=1514)
            -> Single-row index lookup on s using PRIMARY (sale_id = si.sale_id)  (cost=0.25 rows=1) (actual time=536e-6..553e-6 rows=1 loops=13454)

```

</details>

---

### Q2: 90-Day Windowed Daily Sales Aggregation (idx_sale_sold_at / ProductClassView)

Range-filtered daily sales aggregation over the last 90 days (validates `idx_sale_sold_at` range scan driving `SaleItem` join).

```sql
SELECT poi.product_id, DATE(s.sold_at) AS sale_date,
       SUM(si.quantity) AS qty_sold,
       SUM(si.quantity * si.unit_price) AS revenue
FROM SaleItem si
JOIN Sale s                ON s.sale_id = si.sale_id
JOIN StockBatch sb         ON sb.batch_id = si.batch_id
JOIN PurchaseOrderItem poi ON poi.po_item_id = sb.po_item_id
WHERE s.sold_at >= CURDATE() - INTERVAL 90 DAY
GROUP BY poi.product_id, DATE(s.sold_at)
```

#### BEFORE (Unindexed `grocery_explain_tmp` — No Secondary / FK Indexes)

| id | select_type | table | type | possible_keys | key | key_len | ref | rows | filtered | Extra |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | SIMPLE | si | ALL | NULL | NULL | NULL | NULL | 13476 | 100.0 | Using temporary |
| 1 | SIMPLE | sb | eq_ref | PRIMARY | PRIMARY | 4 | grocery_explain_tmp.si.batch_id | 1 | 100.0 | NULL |
| 1 | SIMPLE | poi | eq_ref | PRIMARY | PRIMARY | 4 | grocery_explain_tmp.sb.po_item_id | 1 | 100.0 | NULL |
| 1 | SIMPLE | s | eq_ref | PRIMARY | PRIMARY | 4 | grocery_explain_tmp.si.sale_id | 1 | 33.33 | Using where |

<details><summary>EXPLAIN ANALYZE (BEFORE)</summary>

```text
-> Table scan on <temporary>  (actual time=27.5..27.5 rows=1374 loops=1)
    -> Aggregate using temporary table  (actual time=27.5..27.5 rows=1374 loops=1)
        -> Nested loop inner join  (cost=15522 rows=4492) (actual time=12..25 rows=6778 loops=1)
            -> Nested loop inner join  (cost=10805 rows=13476) (actual time=0.128..19.5 rows=13454 loops=1)
                -> Nested loop inner join  (cost=6088 rows=13476) (actual time=0.127..11 rows=13454 loops=1)
                    -> Table scan on si  (cost=1372 rows=13476) (actual time=0.124..2.14 rows=13454 loops=1)
                    -> Single-row index lookup on sb using PRIMARY (batch_id = si.batch_id)  (cost=0.25 rows=1) (actual time=557e-6..575e-6 rows=1 loops=13454)
                -> Single-row index lookup on poi using PRIMARY (po_item_id = sb.po_item_id)  (cost=0.25 rows=1) (actual time=528e-6..546e-6 rows=1 loops=13454)
            -> Filter: (s.sold_at >= <cache>((curdate() - interval 90 day)))  (cost=0.25 rows=0.333) (actual time=313e-6..338e-6 rows=0.504 loops=13454)
                -> Single-row index lookup on s using PRIMARY (sale_id = si.sale_id)  (cost=0.25 rows=1) (actual time=211e-6..228e-6 rows=1 loops=13454)

```

</details>

#### AFTER (Indexed `grocery_db` — Secondary Indexes Applied)

| id | select_type | table | type | possible_keys | key | key_len | ref | rows | filtered | Extra |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | SIMPLE | s | range | PRIMARY,idx_sale_sold_at | idx_sale_sold_at | 5 | NULL | 2064 | 100.0 | Using where; Using index; Using temporary |
| 1 | SIMPLE | si | ref | idx_saleitem_batch,idx_saleitem_sale | idx_saleitem_sale | 4 | grocery_db.s.sale_id | 3 | 100.0 | NULL |
| 1 | SIMPLE | sb | eq_ref | PRIMARY,idx_stockbatch_po_item | PRIMARY | 4 | grocery_db.si.batch_id | 1 | 100.0 | NULL |
| 1 | SIMPLE | poi | eq_ref | PRIMARY | PRIMARY | 4 | grocery_db.sb.po_item_id | 1 | 100.0 | NULL |

<details><summary>EXPLAIN ANALYZE (AFTER)</summary>

```text
-> Table scan on <temporary>  (actual time=18..18.1 rows=1374 loops=1)
    -> Aggregate using temporary table  (actual time=18..18 rows=1374 loops=1)
        -> Nested loop inner join  (cost=7294 rows=6553) (actual time=0.0407..15.3 rows=6778 loops=1)
            -> Nested loop inner join  (cost=5001 rows=6553) (actual time=0.0387..11 rows=6778 loops=1)
                -> Nested loop inner join  (cost=2707 rows=6553) (actual time=0.0361..6.38 rows=6778 loops=1)
                    -> Filter: (s.sold_at >= <cache>((curdate() - interval 90 day)))  (cost=414 rows=2064) (actual time=0.0285..0.362 rows=2064 loops=1)
                        -> Covering index range scan on s using idx_sale_sold_at over ('2026-09-05 00:00:00' <= sold_at)  (cost=414 rows=2064) (actual time=0.0274..0.247 rows=2064 loops=1)
                    -> Index lookup on si using idx_saleitem_sale (sale_id = s.sale_id)  (cost=0.794 rows=3.17) (actual time=0.00231..0.00275 rows=3.28 loops=2064)
                -> Single-row index lookup on sb using PRIMARY (batch_id = si.batch_id)  (cost=0.25 rows=1) (actual time=579e-6..596e-6 rows=1 loops=6778)
            -> Single-row index lookup on poi using PRIMARY (po_item_id = sb.po_item_id)  (cost=0.25 rows=1) (actual time=537e-6..555e-6 rows=1 loops=6778)

```

</details>

---

### Q3: FEFO StockBatch Lookup (SellProduct Cursor Query)

Hot-path FEFO allocation query inside `SellProduct` for Tomato (`product_id = 4`), verifying `idx_poi_product`, `idx_stockbatch_po_item`, and `idx_stockbatch_expiry_remaining`.

```sql
SELECT sb.batch_id, sb.quantity_remaining
FROM StockBatch sb
JOIN PurchaseOrderItem poi ON poi.po_item_id = sb.po_item_id
WHERE poi.product_id = 4
  AND sb.quantity_remaining > 0
  AND sb.expiry_date >= CURDATE()
ORDER BY sb.expiry_date, sb.batch_id
```

#### BEFORE (Unindexed `grocery_explain_tmp` — No Secondary / FK Indexes)

| id | select_type | table | type | possible_keys | key | key_len | ref | rows | filtered | Extra |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | SIMPLE | sb | ALL | NULL | NULL | NULL | NULL | 1514 | 11.11 | Using where; Using filesort |
| 1 | SIMPLE | poi | eq_ref | PRIMARY | PRIMARY | 4 | grocery_explain_tmp.sb.po_item_id | 1 | 10.0 | Using where |

<details><summary>EXPLAIN ANALYZE (BEFORE)</summary>

```text
-> Nested loop inner join  (cost=313 rows=151) (actual time=0.275..0.288 rows=1 loops=1)
    -> Sort: sb.expiry_date, sb.batch_id  (cost=120 rows=1514) (actual time=0.265..0.266 rows=24 loops=1)
        -> Filter: ((sb.quantity_remaining > 0.00) and (sb.expiry_date >= <cache>(curdate())))  (cost=120 rows=1514) (actual time=0.253..0.258 rows=24 loops=1)
            -> Table scan on sb  (cost=120 rows=1514) (actual time=0.0223..0.207 rows=1514 loops=1)
    -> Filter: (poi.product_id = 4)  (cost=0.25 rows=0.1) (actual time=882e-6..884e-6 rows=0.0417 loops=24)
        -> Single-row index lookup on poi using PRIMARY (po_item_id = sb.po_item_id)  (cost=0.25 rows=1) (actual time=755e-6..776e-6 rows=1 loops=24)

```

</details>

#### AFTER (Indexed `grocery_db` — Secondary Indexes Applied)

| id | select_type | table | type | possible_keys | key | key_len | ref | rows | filtered | Extra |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | SIMPLE | sb | range | idx_stockbatch_expiry_remaining,idx_stockbatch_po_item | idx_stockbatch_expiry_remaining | 10 | NULL | 58 | 33.33 | Using index condition; Using filesort |
| 1 | SIMPLE | poi | eq_ref | PRIMARY,idx_poi_product | PRIMARY | 4 | grocery_db.sb.po_item_id | 1 | 5.44 | Using where |

<details><summary>EXPLAIN ANALYZE (AFTER)</summary>

```text
-> Nested loop inner join  (cost=37 rows=3.16) (actual time=0.047..0.0573 rows=1 loops=1)
    -> Sort: sb.expiry_date, sb.batch_id  (cost=26.4 rows=58) (actual time=0.0332..0.0337 rows=24 loops=1)
        -> Index range scan on sb using idx_stockbatch_expiry_remaining over ('2026-12-04' <= expiry_date AND 0.00 < quantity_remaining), with index condition: ((sb.quantity_remaining > 0.00) and (sb.expiry_date >= <cache>(curdate())))  (cost=26.4 rows=58) (actual time=0.0237..0.0253 rows=24 loops=1)
    -> Filter: (poi.product_id = 4)  (cost=0.25 rows=0.0544) (actual time=913e-6..915e-6 rows=0.0417 loops=24)
        -> Single-row index lookup on poi using PRIMARY (po_item_id = sb.po_item_id)  (cost=0.25 rows=1) (actual time=807e-6..826e-6 rows=1 loops=24)

```

</details>

---

## 3. Performance Summary — Why These Indexes Matter

1. **Eliminating `ALL` Table Scans on `SaleItem` & `Sale` (`Q1` & `Q2`):**
   - Without secondary indexes, MySQL starts with a full table scan (`type = ALL`) across all 13,454 rows of `SaleItem` in both `Q1` and `Q2` (`cost=29671` for `Q1`, `cost=15522` for `Q2`).
   - With secondary indexes on `Q1` (`DailyProductSalesView`), MySQL drives the join from the tiny `Product` table (`20` rows) via `idx_poi_product` (`ref`), `idx_stockbatch_po_item` (`ref`, `Using index`), and `idx_saleitem_batch` (`ref`), cutting optimizer cost to `cost=11354` (**61.7% cost reduction**).
   - On `Q2` (90-day windowed aggregation used by `ProductClassView`), `idx_sale_sold_at` enables an index **`range`** scan on `Sale` (cutting `Sale` rows examined to only the last 90 days) followed by **`ref`** lookups into `SaleItem` via `idx_saleitem_sale` (`cost=7294`, **53.0% cost reduction**), avoiding scanning older sales altogether.
2. **Fast FEFO Batch Selection Under Row Locking (`Q3`):**
   - Every POS checkout line runs `SellProduct`, which queries active batches (`quantity_remaining > 0 AND expiry_date >= CURDATE()`) ordered by `(expiry_date, batch_id)`.
   - Without secondary indexes, MySQL performs a full table scan (`type = ALL`, 1,514 rows) across the entire `StockBatch` history (`cost=313`, `0.288 ms`).
   - With `idx_stockbatch_expiry_remaining (expiry_date, quantity_remaining)`, MySQL performs a tight index **`range`** scan (`Using index condition`) touching only the non-expired batches, cutting optimizer cost to `cost=37` (**8.5x reduction**) and execution time to `0.0573 ms` (**~5.0x speedup**), minimizing lock contention under `FOR UPDATE` in `trg_saleitem_guard`.
3. **Supporting Automated Expiry & Analytics:**
   - `idx_stockbatch_expiry_remaining` also accelerates `ExpireBatches()` (`WHERE expiry_date < CURDATE() AND quantity_remaining > 0`) and `usable_stock()`.
   - `idx_forecast_product_date (product_id, target_date)`, `idx_reorder_status (status)`, and `idx_wastage_batch (batch_id)` ensure forecast lookups, pending-suggestion dashboards, and wastage rollups stay indexed as data grows.
