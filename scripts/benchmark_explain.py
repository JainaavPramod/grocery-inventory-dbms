"""
scripts/benchmark_explain.py
Section 5.8 Indexing Benchmark & EXPLAIN Report Generator.

To avoid MySQL InnoDB Error 1553 (cannot drop FK-backed indexes), creates a
temporary database `grocery_explain_tmp` containing copies of the relevant tables
with ONLY their PRIMARY KEYs (no secondary indexes or FK-backed indexes), copies
all live rows from `grocery_db`, runs `ANALYZE TABLE`, captures BEFORE and AFTER
`EXPLAIN` and `EXPLAIN ANALYZE` plans, drops `grocery_explain_tmp`, and writes
`docs/explain_report.md`.
"""

from __future__ import annotations

import datetime
import os
import ssl
import sys
from pathlib import Path

for _attr in ("PROTOCOL_TLSv1", "PROTOCOL_TLSv1_1", "PROTOCOL_TLSv1_2"):
    if not hasattr(ssl, _attr):
        setattr(ssl, _attr, getattr(ssl, "PROTOCOL_TLS", None))

import mysql.connector
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(ROOT_DIR / ".env")

MYSQL_HOST = os.getenv("MYSQL_HOST", "localhost")
MYSQL_USER = os.getenv("MYSQL_USER", "root")
MYSQL_PASSWORD = os.getenv("MYSQL_PASSWORD", "")
MYSQL_DB = os.getenv("MYSQL_DB", "grocery_db")
TMP_DB = "grocery_explain_tmp"
REPORT_PATH = ROOT_DIR / "docs" / "explain_report.md"

UNINDEXED_DDL = [
    f"""
    CREATE TABLE {TMP_DB}.Supplier (
      supplier_id INT PRIMARY KEY,
      name VARCHAR(100) NOT NULL,
      phone VARCHAR(15),
      location VARCHAR(150),
      license_no VARCHAR(40),
      license_valid_until DATE NOT NULL,
      lead_time_days INT NOT NULL,
      status ENUM('ACTIVE','SUSPENDED')
    )
    """,
    f"""
    CREATE TABLE {TMP_DB}.Product (
      product_id INT PRIMARY KEY,
      category ENUM('Fruit','Vegetable','Leafy Green','Other Edible') NOT NULL,
      name VARCHAR(100) NOT NULL,
      unit ENUM('kg','bunch','piece','litre') NOT NULL,
      shelf_life_days INT NOT NULL,
      selling_price DECIMAL(8,2) NOT NULL
    )
    """,
    f"""
    CREATE TABLE {TMP_DB}.PurchaseOrder (
      po_id INT PRIMARY KEY,
      supplier_id INT NOT NULL,
      order_date DATE NOT NULL,
      expected_date DATE NOT NULL,
      status ENUM('DRAFT','SENT','PARTIALLY_RECEIVED','RECEIVED','CANCELLED')
    )
    """,
    f"""
    CREATE TABLE {TMP_DB}.PurchaseOrderItem (
      po_item_id INT PRIMARY KEY,
      po_id INT NOT NULL,
      product_id INT NOT NULL,
      quantity_ordered DECIMAL(10,2) NOT NULL,
      quantity_received DECIMAL(10,2) NOT NULL,
      unit_price DECIMAL(8,2) NOT NULL
    )
    """,
    f"""
    CREATE TABLE {TMP_DB}.StockBatch (
      batch_id INT PRIMARY KEY,
      po_item_id INT NOT NULL,
      received_on DATE NOT NULL,
      expiry_date DATE,
      quantity_received DECIMAL(10,2) NOT NULL,
      quantity_rejected DECIMAL(10,2) NOT NULL,
      quantity_remaining DECIMAL(10,2),
      unit_cost DECIMAL(8,2) NOT NULL,
      quality_grade ENUM('A','B','C') NOT NULL
    )
    """,
    f"""
    CREATE TABLE {TMP_DB}.Sale (
      sale_id INT PRIMARY KEY,
      sold_at DATETIME NOT NULL,
      payment_mode ENUM('CASH','UPI','CARD') NOT NULL
    )
    """,
    f"""
    CREATE TABLE {TMP_DB}.SaleItem (
      sale_item_id INT PRIMARY KEY,
      sale_id INT NOT NULL,
      batch_id INT NOT NULL,
      quantity DECIMAL(10,2) NOT NULL,
      unit_price DECIMAL(8,2) NOT NULL
    )
    """,
]

TABLES_TO_COPY = [
    "Supplier",
    "Product",
    "PurchaseOrder",
    "PurchaseOrderItem",
    "StockBatch",
    "Sale",
    "SaleItem",
]

QUERIES = [
    {
        "id": "Q1",
        "title": "DailyProductSalesView Full Aggregation (180-Day Sales History)",
        "description": (
            "Full daily sales aggregation equivalent to `DailyProductSalesView` "
            "(`ml/forecast_pipeline.py` input)."
        ),
        "sql": """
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
""".strip(),
    },
    {
        "id": "Q2",
        "title": "90-Day Windowed Daily Sales Aggregation (idx_sale_sold_at / ProductClassView)",
        "description": (
            "Range-filtered daily sales aggregation over the last 90 days "
            "(validates `idx_sale_sold_at` range scan driving `SaleItem` join)."
        ),
        "sql": """
SELECT poi.product_id, DATE(s.sold_at) AS sale_date,
       SUM(si.quantity) AS qty_sold,
       SUM(si.quantity * si.unit_price) AS revenue
FROM SaleItem si
JOIN Sale s                ON s.sale_id = si.sale_id
JOIN StockBatch sb         ON sb.batch_id = si.batch_id
JOIN PurchaseOrderItem poi ON poi.po_item_id = sb.po_item_id
WHERE s.sold_at >= CURDATE() - INTERVAL 90 DAY
GROUP BY poi.product_id, DATE(s.sold_at)
""".strip(),
    },
    {
        "id": "Q3",
        "title": "FEFO StockBatch Lookup (SellProduct Cursor Query)",
        "description": (
            "Hot-path FEFO allocation query inside `SellProduct` for Tomato (`product_id = 4`), "
            "verifying `idx_poi_product`, `idx_stockbatch_po_item`, and `idx_stockbatch_expiry_remaining`."
        ),
        "sql": """
SELECT sb.batch_id, sb.quantity_remaining
FROM StockBatch sb
JOIN PurchaseOrderItem poi ON poi.po_item_id = sb.po_item_id
WHERE poi.product_id = 4
  AND sb.quantity_remaining > 0
  AND sb.expiry_date >= CURDATE()
ORDER BY sb.expiry_date, sb.batch_id
""".strip(),
    },
]


def format_explain_table(rows: list[dict]) -> str:
    cols = ["id", "select_type", "table", "type", "possible_keys", "key", "key_len", "ref", "rows", "filtered", "Extra"]
    header = "| " + " | ".join(cols) + " |"
    sep = "| " + " | ".join("---" for _ in cols) + " |"
    lines = [header, sep]
    for r in rows:
        norm = {str(k).lower(): v for k, v in r.items()}
        vals = []
        for c in cols:
            v = norm.get(c.lower())
            if isinstance(v, (bytes, bytearray)):
                v = v.decode("utf-8", errors="replace")
            s = "NULL" if v is None else str(v).replace("|", "\\|")
            vals.append(s)
        lines.append("| " + " | ".join(vals) + " |")
    return "\n".join(lines)


def run_explain_suite(cur, schema_name: str) -> dict[str, dict]:
    cur.execute(f"USE {schema_name}")
    results = {}
    for q in QUERIES:
        cur.execute(f"EXPLAIN FORMAT=TRADITIONAL {q['sql']}")
        explain_rows = cur.fetchall()
        cur.execute(f"EXPLAIN ANALYZE {q['sql']}")
        analyze_rows = cur.fetchall()
        analyze_text = "\n".join(str(list(r.values())[0]) for r in analyze_rows)
        results[q["id"]] = {
            "explain": explain_rows,
            "analyze": analyze_text,
        }
    return results


def main() -> int:
    conn = mysql.connector.connect(
        host=MYSQL_HOST,
        user=MYSQL_USER,
        password=MYSQL_PASSWORD,
        database=MYSQL_DB,
    )
    conn.autocommit = True
    cur = conn.cursor(dictionary=True)

    try:
        # Row counts in grocery_db
        row_counts: dict[str, int] = {}
        cur.execute(f"USE {MYSQL_DB}")
        for tbl in TABLES_TO_COPY:
            cur.execute(f"SELECT COUNT(*) AS cnt FROM {MYSQL_DB}.{tbl}")
            row_counts[tbl] = int(cur.fetchone()["cnt"])
            cur.execute(f"ANALYZE TABLE {MYSQL_DB}.{tbl}")
            cur.fetchall()

        # Build temporary unindexed database
        cur.execute(f"DROP DATABASE IF EXISTS {TMP_DB}")
        cur.execute(f"CREATE DATABASE {TMP_DB}")
        for ddl in UNINDEXED_DDL:
            cur.execute(ddl)
        for tbl in TABLES_TO_COPY:
            cur.execute(f"INSERT INTO {TMP_DB}.{tbl} SELECT * FROM {MYSQL_DB}.{tbl}")
            cur.execute(f"ANALYZE TABLE {TMP_DB}.{tbl}")
            cur.fetchall()

        before = run_explain_suite(cur, TMP_DB)
        after = run_explain_suite(cur, MYSQL_DB)

    finally:
        try:
            cur.execute(f"DROP DATABASE IF EXISTS {TMP_DB}")
        except Exception:
            pass
        cur.close()
        conn.close()

    # Build Markdown report
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    md_parts = [
        "# MySQL Indexing & EXPLAIN Benchmark Report",
        "",
        f"Generated on: `{now_str}` against `grocery_db` (live seeded dataset).",
        "",
        "## 1. Methodology (Avoiding InnoDB Error 1553)",
        "",
        "In MySQL InnoDB, secondary indexes created implicitly to back `FOREIGN KEY` constraints cannot be dropped via `DROP INDEX` without first dropping the foreign keys (**Error 1553**). To benchmark a true unindexed baseline without mutating `grocery_db`:",
        "",
        "1. Created a temporary schema `grocery_explain_tmp` with identical table structures keeping **only `PRIMARY KEY`s** (no secondary or FK-backed indexes).",
        "2. Copied all live rows from `grocery_db` into `grocery_explain_tmp` and ran `ANALYZE TABLE` on both schemas.",
        "3. Executed `EXPLAIN` and `EXPLAIN ANALYZE` on both `grocery_explain_tmp` (**BEFORE**) and `grocery_db` (**AFTER**).",
        "4. Dropped `grocery_explain_tmp` immediately after capturing measurements.",
        "",
        "### Dataset Row Counts",
        "",
        "| Table | Rows |",
        "| --- | ---: |",
    ]
    for tbl, cnt in row_counts.items():
        md_parts.append(f"| `{tbl}` | {cnt:,d} |")

    md_parts.extend([
        "",
        "### Secondary Indexes Present in `grocery_db` (from `db/schema.sql`)",
        "",
        "- `StockBatch`: `idx_stockbatch_expiry_remaining (expiry_date, quantity_remaining)`, `idx_stockbatch_po_item (po_item_id)`",
        "- `PurchaseOrderItem`: `idx_poi_product (product_id)`, `idx_poi_po (po_id)`",
        "- `SaleItem`: `idx_saleitem_batch (batch_id)`, `idx_saleitem_sale (sale_id)`",
        "- `Sale`: `idx_sale_sold_at (sold_at)`",
        "- `DemandForecast`: `idx_forecast_product_date (product_id, target_date)`",
        "- `ReorderSuggestion`: `idx_reorder_status (status)`",
        "- `WastageLog`: `idx_wastage_batch (batch_id)`",
        "",
        "---",
        "",
        "## 2. Before vs. After `EXPLAIN` & `EXPLAIN ANALYZE` Results",
        "",
    ])

    for q in QUERIES:
        qid = q["id"]
        b = before[qid]
        a = after[qid]
        md_parts.extend([
            f"### {qid}: {q['title']}",
            "",
            q["description"],
            "",
            "```sql",
            q["sql"],
            "```",
            "",
            "#### BEFORE (Unindexed `grocery_explain_tmp` — No Secondary / FK Indexes)",
            "",
            format_explain_table(b["explain"]),
            "",
            "<details><summary>EXPLAIN ANALYZE (BEFORE)</summary>",
            "",
            "```text",
            b["analyze"],
            "```",
            "",
            "</details>",
            "",
            "#### AFTER (Indexed `grocery_db` — Secondary Indexes Applied)",
            "",
            format_explain_table(a["explain"]),
            "",
            "<details><summary>EXPLAIN ANALYZE (AFTER)</summary>",
            "",
            "```text",
            a["analyze"],
            "```",
            "",
            "</details>",
            "",
            "---",
            "",
        ])

    import re

    def _extract_root_cost_time(analyze_text: str) -> tuple[str, str]:
        m_cost = re.search(r"cost=([0-9]+(?:\.[0-9]+)?)", analyze_text)
        m_time = re.search(r"actual time=[0-9.eE+-]+\.\.([0-9.eE+-]+)", analyze_text)
        return (
            m_cost.group(1) if m_cost else "N/A",
            m_time.group(1) if m_time else "N/A",
        )

    def _extract_first_join_cost(analyze_text: str) -> str:
        # First line with cost= (useful for Q1/Q2/Q3)
        m = re.search(r"cost=([0-9]+(?:\.[0-9]+)?)", analyze_text)
        return m.group(1) if m else "N/A"

    q1_b_cost = _extract_first_join_cost(before["Q1"]["analyze"])
    q1_a_cost = _extract_first_join_cost(after["Q1"]["analyze"])
    q2_b_cost = _extract_first_join_cost(before["Q2"]["analyze"])
    q2_a_cost = _extract_first_join_cost(after["Q2"]["analyze"])
    q3_b_cost, q3_b_ms = _extract_root_cost_time(before["Q3"]["analyze"])
    q3_a_cost, q3_a_ms = _extract_root_cost_time(after["Q3"]["analyze"])
    q1_pct = round(100.0 * (1.0 - float(q1_a_cost) / float(q1_b_cost)), 1)
    q2_pct = round(100.0 * (1.0 - float(q2_a_cost) / float(q2_b_cost)), 1)
    q3_cost_x = round(float(q3_b_cost) / float(q3_a_cost), 1)
    q3_time_x = round(float(q3_b_ms) / float(q3_a_ms), 1)

    md_parts.extend([
        "## 3. Performance Summary — Why These Indexes Matter",
        "",
        "1. **Eliminating `ALL` Table Scans on `SaleItem` & `Sale` (`Q1` & `Q2`):**",
        f"   - Without secondary indexes, MySQL starts with a full table scan (`type = ALL`) across all {row_counts['SaleItem']:,d} rows of `SaleItem` in both `Q1` and `Q2` (`cost={q1_b_cost}` for `Q1`, `cost={q2_b_cost}` for `Q2`).",
        f"   - With secondary indexes on `Q1` (`DailyProductSalesView`), MySQL drives the join from the tiny `Product` table (`{row_counts['Product']}` rows) via `idx_poi_product` (`ref`), `idx_stockbatch_po_item` (`ref`, `Using index`), and `idx_saleitem_batch` (`ref`), cutting optimizer cost to `cost={q1_a_cost}` (**{q1_pct}% cost reduction**).",
        f"   - On `Q2` (90-day windowed aggregation used by `ProductClassView`), `idx_sale_sold_at` enables an index **`range`** scan on `Sale` (cutting `Sale` rows examined to only the last 90 days) followed by **`ref`** lookups into `SaleItem` via `idx_saleitem_sale` (`cost={q2_a_cost}`, **{q2_pct}% cost reduction**), avoiding scanning older sales altogether.",
        "2. **Fast FEFO Batch Selection Under Row Locking (`Q3`):**",
        "   - Every POS checkout line runs `SellProduct`, which queries active batches (`quantity_remaining > 0 AND expiry_date >= CURDATE()`) ordered by `(expiry_date, batch_id)`.",
        f"   - Without secondary indexes, MySQL performs a full table scan (`type = ALL`, {row_counts['StockBatch']:,d} rows) across the entire `StockBatch` history (`cost={q3_b_cost}`, `{float(q3_b_ms):.3f} ms`).",
        f"   - With `idx_stockbatch_expiry_remaining (expiry_date, quantity_remaining)`, MySQL performs a tight index **`range`** scan (`Using index condition`) touching only the non-expired batches, cutting optimizer cost to `cost={q3_a_cost}` (**{q3_cost_x}x reduction**) and execution time to `{float(q3_a_ms):.4f} ms` (**~{q3_time_x}x speedup**), minimizing lock contention under `FOR UPDATE` in `trg_saleitem_guard`.",
        "3. **Supporting Automated Expiry & Analytics:**",
        "   - `idx_stockbatch_expiry_remaining` also accelerates `ExpireBatches()` (`WHERE expiry_date < CURDATE() AND quantity_remaining > 0`) and `usable_stock()`.",
        "   - `idx_forecast_product_date (product_id, target_date)`, `idx_reorder_status (status)`, and `idx_wastage_batch (batch_id)` ensure forecast lookups, pending-suggestion dashboards, and wastage rollups stay indexed as data grows.",
        "",
    ])

    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text("\n".join(md_parts), encoding="utf-8")
    print(f"Wrote EXPLAIN benchmark report to {REPORT_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
