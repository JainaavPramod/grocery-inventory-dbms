#!/usr/bin/env python3
"""Generate print-ready 2400x1600 (300 DPI) ER and ER-to-Relational Mapping diagrams.

Outputs:
  - docs/er_diagram.png
  - docs/er_mapping.png

Both diagrams are constructed as precision-routed, XML-validated SVGs on a pure
white background and rasterized cleanly via headless Google Chrome (or cairosvg if
available), then tagged with a 300 DPI (11811 ppm) PNG pHYs metadata chunk.
"""

from __future__ import annotations

import html
import math
import os
import shutil
import struct
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zlib
from dataclasses import dataclass, field
from pathlib import Path

CANVAS_W = 2400
CANVAS_H = 1600
DPI_300_PPM = 11811  # 300 dots/inch / 0.0254 m/inch = 11811.0236 px/m
FONT_FAMILY = "'Helvetica Neue', Helvetica, Arial, 'DejaVu Sans', sans-serif"
MONO_FONT = "'SF Mono', Menlo, Monaco, Consolas, 'Liberation Mono', monospace"

CHROME_PATHS = [
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    shutil.which("google-chrome") or "",
    shutil.which("chromium") or "",
]


# ---------------------------------------------------------------------------
# PNG 300-DPI Metadata Helper & SVG-to-PNG Renderer
# ---------------------------------------------------------------------------

def set_png_dpi(png_path: Path, ppm: int = DPI_300_PPM) -> None:
    """Insert or replace the PNG pHYs chunk so image metadata reports 300 DPI."""
    data = png_path.read_bytes()
    signature = b"\x89PNG\r\n\x1a\n"
    if not data.startswith(signature):
        raise ValueError(f"Not a valid PNG file: {png_path}")

    pos = len(signature)
    chunks: list[tuple[bytes, bytes]] = []
    while pos < len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        ctype = data[pos + 4 : pos + 8]
        cdata = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype != b"pHYs":
            chunks.append((ctype, cdata))

    phys_data = struct.pack(">IIB", ppm, ppm, 1)  # 1 = meter
    new_chunks = [chunks[0], (b"pHYs", phys_data)] + chunks[1:]

    out = bytearray(signature)
    for ctype, cdata in new_chunks:
        out.extend(struct.pack(">I", len(cdata)))
        out.extend(ctype)
        out.extend(cdata)
        crc = zlib.crc32(ctype + cdata) & 0xFFFFFFFF
        out.extend(struct.pack(">I", crc))
    png_path.write_bytes(bytes(out))


def read_png_info(png_path: Path) -> tuple[int, int, int]:
    """Return (width, height, dpi) from a PNG file."""
    data = png_path.read_bytes()
    pos = 8
    w = h = dpi = 0
    while pos < len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        ctype = data[pos + 4 : pos + 8]
        cdata = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            w, h = struct.unpack(">II", cdata[:8])
        elif ctype == b"pHYs":
            ppm_x, _, unit = struct.unpack(">IIB", cdata)
            if unit == 1:
                dpi = round(ppm_x * 0.0254)
    return w, h, dpi


def render_svg_to_png(svg_content: str, out_png: Path) -> None:
    """Validate XML well-formedness and render an SVG at 2400x1600 into a 300-DPI PNG."""
    ET.fromstring(svg_content)
    out_png.parent.mkdir(parents=True, exist_ok=True)
    chrome_bin = next((p for p in CHROME_PATHS if p and os.path.exists(p)), None)

    if chrome_bin:
        with tempfile.TemporaryDirectory(prefix="diagram_render_") as tmpdir:
            tmp = Path(tmpdir)
            html_file = tmp / "canvas.html"
            profile_dir = tmp / "chrome_profile"
            profile_dir.mkdir()
            html_doc = (
                "<!DOCTYPE html>\n"
                "<html><head><meta charset='utf-8'>"
                "<style>"
                "html, body { margin: 0; padding: 0; width: 2400px; height: 1600px; "
                "overflow: hidden; background: #FFFFFF; font-size: 0; }"
                "svg { display: block; width: 2400px; height: 1600px; }"
                "</style></head><body>"
                f"{svg_content}"
                "</body></html>"
            )
            html_file.write_text(html_doc, encoding="utf-8")

            cmd = [
                chrome_bin,
                "--headless",
                "--no-sandbox",
                "--disable-gpu",
                f"--user-data-dir={profile_dir}",
                f"--window-size={CANVAS_W},{CANVAS_H}",
                "--force-device-scale-factor=1",
                "--hide-scrollbars",
                f"--screenshot={out_png}",
                html_file.as_uri(),
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
            if not out_png.exists() or out_png.stat().st_size == 0:
                raise RuntimeError(
                    f"Headless Chrome failed to render {out_png}:\n{proc.stderr}"
                )
        set_png_dpi(out_png, DPI_300_PPM)
        return

    try:
        import cairosvg  # type: ignore

        cairosvg.svg2png(
            bytestring=svg_content.encode("utf-8"),
            write_to=str(out_png),
            output_width=CANVAS_W,
            output_height=CANVAS_H,
        )
        set_png_dpi(out_png, DPI_300_PPM)
        return
    except ImportError as exc:
        raise RuntimeError(
            "Neither Google Chrome nor cairosvg is available to render SVG to PNG."
        ) from exc


# ---------------------------------------------------------------------------
# Geometry Helpers
# ---------------------------------------------------------------------------

def esc(text: str) -> str:
    return html.escape(text, quote=True)


def rect_boundary_point(
    cx: float, cy: float, w: float, h: float, tx: float, ty: float
) -> tuple[float, float]:
    """Intersection point of ray (cx, cy)->(tx, ty) with rectangle border."""
    dx = tx - cx
    dy = ty - cy
    if abs(dx) < 1e-9 and abs(dy) < 1e-9:
        return cx, cy
    sx = (w / 2.0) / abs(dx) if abs(dx) > 1e-9 else float("inf")
    sy = (h / 2.0) / abs(dy) if abs(dy) > 1e-9 else float("inf")
    t = min(sx, sy)
    return cx + dx * t, cy + dy * t


def diamond_boundary_point(
    cx: float, cy: float, rw: float, rh: float, tx: float, ty: float
) -> tuple[float, float]:
    """Intersection point of ray (cx, cy)->(tx, ty) with diamond border."""
    dx = tx - cx
    dy = ty - cy
    if abs(dx) < 1e-9 and abs(dy) < 1e-9:
        return cx, cy
    denom = abs(dx) / rw + abs(dy) / rh
    t = 1.0 / denom
    return cx + dx * t, cy + dy * t


def ellipse_boundary_point(
    cx: float, cy: float, rx: float, ry: float, tx: float, ty: float
) -> tuple[float, float]:
    """Intersection point of ray (cx, cy)->(tx, ty) with ellipse border."""
    dx = tx - cx
    dy = ty - cy
    if abs(dx) < 1e-9 and abs(dy) < 1e-9:
        return cx, cy
    denom = math.hypot(dx / rx, dy / ry)
    t = 1.0 / denom
    return cx + dx * t, cy + dy * t


# ---------------------------------------------------------------------------
# Diagram 1: Elmasri & Navathe / Chen ER Diagram
# ---------------------------------------------------------------------------

@dataclass
class EREntity:
    name: str
    cx: float
    cy: float
    w: float
    h: float = 54.0
    attrs: list[tuple[str, bool, float, float]] = field(default_factory=list)


@dataclass
class ERRelationship:
    name: str
    cx: float
    cy: float
    rw: float
    rh: float
    left_entity: str
    left_card: str
    left_total: bool
    right_entity: str
    right_card: str
    right_total: bool
    left_label_side: int = 1
    right_label_side: int = 1
    attrs: list[tuple[str, bool, float, float]] = field(default_factory=list)


def oval_width(label: str) -> float:
    return max(108.0, len(label) * 7.7 + 28.0)


def build_er_diagram_svg() -> str:
    # 10 Strong Entities with exact attributes and clean non-overlapping oval fans
    entities: dict[str, EREntity] = {
        "Supplier": EREntity(
            name="Supplier",
            cx=475,
            cy=325,
            w=170,
            attrs=[
                ("supplier_id", True, 315, 148),
                ("name", False, 155, 178),
                ("location", False, 125, 245),
                ("license_no", False, 118, 312),
                ("license_valid_until", False, 130, 380),
                ("lead_time_days", False, 165, 446),
                ("status", False, 285, 488),
            ],
        ),
        "Product": EREntity(
            name="Product",
            cx=1790,
            cy=325,
            w=165,
            attrs=[
                ("product_id", True, 1620, 148),
                ("name", False, 1785, 136),
                ("category", False, 1950, 148),
                ("unit", False, 2095, 192),
                ("shelf_life_days", False, 2195, 256),
                ("selling_price", False, 2215, 326),
            ],
        ),
        "ReorderSuggestion": EREntity(
            name="ReorderSuggestion",
            cx=1135,
            cy=490,
            w=215,
            attrs=[
                ("suggestion_id", True, 975, 368),
                ("suggested_qty", False, 1085, 322),
                ("status", False, 1205, 326),
                ("decided_at", False, 1295, 376),
            ],
        ),
        "PurchaseOrder": EREntity(
            name="PurchaseOrder",
            cx=475,
            cy=820,
            w=185,
            attrs=[
                ("po_id", True, 250, 710),
                ("order_date", False, 160, 778),
                ("expected_date", False, 160, 854),
                ("status", False, 255, 920),
            ],
        ),
        "DemandForecast": EREntity(
            name="DemandForecast",
            cx=2065,
            cy=730,
            w=195,
            attrs=[
                ("forecast_id", True, 2225, 560),
                ("target_date", False, 2285, 632),
                ("model_name", False, 2292, 706),
                ("predicted_qty", False, 2282, 780),
                ("run_ref", False, 2225, 850),
            ],
        ),
        "PurchaseOrderItem": EREntity(
            name="PurchaseOrderItem",
            cx=925,
            cy=1025,
            w=215,
            attrs=[
                ("po_item_id", True, 650, 1085),
                ("quantity_ordered", False, 735, 1158),
                ("quantity_received", False, 915, 1185),
                ("unit_price", False, 1070, 1142),
            ],
        ),
        "StockBatch": EREntity(
            name="StockBatch",
            cx=1575,
            cy=1025,
            w=175,
            attrs=[
                ("batch_id", True, 1368, 1280),
                ("quantity_received", False, 1400, 1368),
                ("unit_cost", False, 1480, 1455),
                ("received_on", False, 1568, 1392),
                ("quantity_rejected", False, 1656, 1460),
                ("quality_grade", False, 1742, 1372),
                ("quantity_remaining", False, 1842, 1326),
                ("expiry_date", False, 1878, 1234),
            ],
        ),
        "WastageLog": EREntity(
            name="WastageLog",
            cx=2095,
            cy=1275,
            w=175,
            attrs=[
                ("wastage_id", True, 2235, 1165),
                ("quantity", False, 2292, 1355),
                ("reason", False, 2205, 1445),
                ("logged_at", False, 2060, 1475),
            ],
        ),
        "SaleItem": EREntity(
            name="SaleItem",
            cx=1040,
            cy=1385,
            w=160,
            attrs=[
                ("sale_item_id", True, 880, 1505),
                ("quantity", False, 1040, 1525),
                ("unit_price", False, 1195, 1505),
            ],
        ),
        "Sale": EREntity(
            name="Sale",
            cx=475,
            cy=1385,
            w=150,
            attrs=[
                ("sale_id", True, 250, 1295),
                ("payment_mode", False, 195, 1385),
                ("sold_at", False, 255, 1475),
            ],
        ),
    }

    # Exact 13 relationships
    relationships: list[ERRelationship] = [
        ERRelationship(
            name="Supplies",
            cx=1135,
            cy=215,
            rw=82,
            rh=36,
            left_entity="Supplier",
            left_card="M",
            left_total=False,
            right_entity="Product",
            right_card="N",
            right_total=False,
            left_label_side=-1,
            right_label_side=1,
            attrs=[
                ("agreed_price", False, 990, 132),
                ("moq", False, 1135, 122),
                ("lead_time_days", False, 1280, 132),
            ],
        ),
        ERRelationship(
            name="Receives_Order",
            cx=475,
            cy=572,
            rw=92,
            rh=36,
            left_entity="Supplier",
            left_card="1",
            left_total=False,
            right_entity="PurchaseOrder",
            right_card="N",
            right_total=True,
            left_label_side=1,
            right_label_side=1,
        ),
        ERRelationship(
            name="Contains",
            cx=700,
            cy=922,
            rw=78,
            rh=34,
            left_entity="PurchaseOrder",
            left_card="1",
            left_total=True,
            right_entity="PurchaseOrderItem",
            right_card="N",
            right_total=True,
            left_label_side=1,
            right_label_side=1,
        ),
        ERRelationship(
            name="Ordered_In",
            cx=1360,
            cy=675,
            rw=82,
            rh=35,
            left_entity="Product",
            left_card="1",
            left_total=False,
            right_entity="PurchaseOrderItem",
            right_card="N",
            right_total=True,
            left_label_side=-1,
            right_label_side=-1,
        ),
        ERRelationship(
            name="Fulfilled_By",
            cx=1255,
            cy=1025,
            rw=82,
            rh=35,
            left_entity="PurchaseOrderItem",
            left_card="1",
            left_total=False,
            right_entity="StockBatch",
            right_card="N",
            right_total=True,
            left_label_side=-1,
            right_label_side=-1,
        ),
        ERRelationship(
            name="Stocked_As",
            cx=1682,
            cy=675,
            rw=82,
            rh=35,
            left_entity="Product",
            left_card="1",
            left_total=False,
            right_entity="StockBatch",
            right_card="N",
            right_total=True,
            left_label_side=1,
            right_label_side=1,
        ),
        ERRelationship(
            name="Logs_Wastage",
            cx=1835,
            cy=1150,
            rw=90,
            rh=36,
            left_entity="StockBatch",
            left_card="1",
            left_total=False,
            right_entity="WastageLog",
            right_card="N",
            right_total=True,
            left_label_side=-1,
            right_label_side=-1,
        ),
        ERRelationship(
            name="Includes",
            cx=758,
            cy=1385,
            rw=76,
            rh=34,
            left_entity="Sale",
            left_card="1",
            left_total=True,
            right_entity="SaleItem",
            right_card="N",
            right_total=True,
            left_label_side=-1,
            right_label_side=-1,
        ),
        ERRelationship(
            name="Deducted_From",
            cx=1305,
            cy=1205,
            rw=92,
            rh=36,
            left_entity="StockBatch",
            left_card="1",
            left_total=False,
            right_entity="SaleItem",
            right_card="N",
            right_total=True,
            left_label_side=-1,
            right_label_side=-1,
        ),
        ERRelationship(
            name="Has_Forecast",
            cx=1935,
            cy=535,
            rw=88,
            rh=36,
            left_entity="Product",
            left_card="1",
            left_total=False,
            right_entity="DemandForecast",
            right_card="N",
            right_total=True,
            left_label_side=1,
            right_label_side=1,
        ),
        ERRelationship(
            name="Suggested_For",
            cx=1462,
            cy=408,
            rw=90,
            rh=35,
            left_entity="Product",
            left_card="1",
            left_total=False,
            right_entity="ReorderSuggestion",
            right_card="N",
            right_total=True,
            left_label_side=-1,
            right_label_side=-1,
        ),
        ERRelationship(
            name="Proposed_To",
            cx=805,
            cy=408,
            rw=86,
            rh=35,
            left_entity="Supplier",
            left_card="1",
            left_total=False,
            right_entity="ReorderSuggestion",
            right_card="N",
            right_total=True,
            left_label_side=1,
            right_label_side=1,
        ),
        ERRelationship(
            name="Converted_To",
            cx=805,
            cy=655,
            rw=88,
            rh=35,
            left_entity="PurchaseOrder",
            left_card="1",
            left_total=False,
            right_entity="ReorderSuggestion",
            right_card="1",
            right_total=False,
            left_label_side=-1,
            right_label_side=-1,
        ),
    ]

    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{CANVAS_W}" height="{CANVAS_H}" '
        f'viewBox="0 0 {CANVAS_W} {CANVAS_H}">',
        '<rect width="100%" height="100%" fill="#FFFFFF"/>',
        f'<rect x="20" y="20" width="{CANVAS_W - 40}" height="{CANVAS_H - 40}" '
        'rx="6" fill="none" stroke="#CBD5E1" stroke-width="1.5"/>',
        f'<text x="{CANVAS_W / 2}" y="58" text-anchor="middle" font-family="{FONT_FAMILY}" '
        'font-size="27" font-weight="700" fill="#0F172A">'
        'Grocery Store Inventory Management and Analysis System — ER Diagram</text>',
        f'<text x="{CANVAS_W / 2}" y="84" text-anchor="middle" font-family="{FONT_FAMILY}" '
        'font-size="14" font-weight="500" fill="#475569">'
        'Chen / Elmasri &amp; Navathe Notation  •  10 Strong Entities  •  13 Relationships  •  '
        'Single Line = Partial Participation  •  Double Line = Total Participation</text>',
    ]

    # Compact legend placed cleanly in the open bottom-center-right space
    parts.append(
        '<g id="legend" transform="translate(1330, 1518)">'
        '<rect x="0" y="0" width="640" height="38" rx="5" fill="#F8FAFC" stroke="#CBD5E1" stroke-width="1.2"/>'
        '<rect x="14" y="10" width="24" height="18" fill="#F1F5F9" stroke="#0F172A" stroke-width="1.8"/>'
        f'<text x="45" y="24" font-family="{FONT_FAMILY}" font-size="12.5" font-weight="600" fill="#1E293B">Entity</text>'
        '<ellipse cx="116" cy="19" rx="18" ry="10" fill="#FFFFFF" stroke="#0F172A" stroke-width="1.6"/>'
        f'<text x="141" y="24" font-family="{FONT_FAMILY}" font-size="12.5" font-weight="600" fill="#1E293B">Attribute</text>'
        '<ellipse cx="224" cy="19" rx="18" ry="10" fill="#FEFCE8" stroke="#0F172A" stroke-width="1.8"/>'
        f'<text x="224" y="22.5" text-anchor="middle" font-family="{FONT_FAMILY}" font-size="10.5" font-weight="700" fill="#0F172A">PK</text>'
        '<line x1="215" y1="24.5" x2="233" y2="24.5" stroke="#0F172A" stroke-width="1.2"/>'
        f'<text x="249" y="24" font-family="{FONT_FAMILY}" font-size="12.5" font-weight="600" fill="#1E293B">Key</text>'
        '<polygon points="302,9 320,19 302,29 284,19" fill="#FFFFFF" stroke="#0F172A" stroke-width="1.7"/>'
        f'<text x="327" y="24" font-family="{FONT_FAMILY}" font-size="12.5" font-weight="600" fill="#1E293B">Rel</text>'
        '<line x1="366" y1="19" x2="396" y2="19" stroke="#0F172A" stroke-width="2.2"/>'
        f'<text x="403" y="24" font-family="{FONT_FAMILY}" font-size="12.5" font-weight="600" fill="#1E293B">Partial</text>'
        '<line x1="462" y1="19" x2="496" y2="19" stroke="#0F172A" stroke-width="7"/>'
        '<line x1="462" y1="19" x2="496" y2="19" stroke="#FFFFFF" stroke-width="3"/>'
        f'<text x="504" y="24" font-family="{FONT_FAMILY}" font-size="12.5" font-weight="600" fill="#1E293B">Total Participation</text>'
        '</g>'
    )

    # Layer 1: Attribute connector lines
    parts.append('<g id="attr-connectors">')
    for ent in entities.values():
        for attr_name, _, ax, ay in ent.attrs:
            p1x, p1y = rect_boundary_point(ent.cx, ent.cy, ent.w, ent.h, ax, ay)
            ow = oval_width(attr_name)
            p2x, p2y = ellipse_boundary_point(ax, ay, ow / 2.0, 17.0, ent.cx, ent.cy)
            parts.append(
                f'<line x1="{p1x:.1f}" y1="{p1y:.1f}" x2="{p2x:.1f}" y2="{p2y:.1f}" '
                'stroke="#475569" stroke-width="1.6"/>'
            )
    for rel in relationships:
        for attr_name, _, ax, ay in rel.attrs:
            p1x, p1y = diamond_boundary_point(rel.cx, rel.cy, rel.rw, rel.rh, ax, ay)
            ow = oval_width(attr_name)
            p2x, p2y = ellipse_boundary_point(ax, ay, ow / 2.0, 17.0, rel.cx, rel.cy)
            parts.append(
                f'<line x1="{p1x:.1f}" y1="{p1y:.1f}" x2="{p2x:.1f}" y2="{p2y:.1f}" '
                'stroke="#475569" stroke-width="1.6"/>'
            )
    parts.append("</g>")

    # Layer 2: Relationship Participation Lines (single or double parallel lines)
    def draw_participation_edge(
        ent: EREntity, rel: ERRelationship, is_total: bool, card: str, label_side: int
    ) -> None:
        ex, ey = rect_boundary_point(ent.cx, ent.cy, ent.w, ent.h, rel.cx, rel.cy)
        dx, dy = diamond_boundary_point(rel.cx, rel.cy, rel.rw, rel.rh, ent.cx, ent.cy)

        if is_total:
            parts.append(
                f'<line x1="{ex:.1f}" y1="{ey:.1f}" x2="{dx:.1f}" y2="{dy:.1f}" '
                'stroke="#0F172A" stroke-width="7.2" stroke-linecap="butt"/>'
            )
            parts.append(
                f'<line x1="{ex:.1f}" y1="{ey:.1f}" x2="{dx:.1f}" y2="{dy:.1f}" '
                'stroke="#FFFFFF" stroke-width="3.2" stroke-linecap="butt"/>'
            )
        else:
            parts.append(
                f'<line x1="{ex:.1f}" y1="{ey:.1f}" x2="{dx:.1f}" y2="{dy:.1f}" '
                'stroke="#0F172A" stroke-width="2.2" stroke-linecap="butt"/>'
            )

        vx = ex - dx
        vy = ey - dy
        seg_len = math.hypot(vx, vy) or 1.0
        ux, uy = vx / seg_len, vy / seg_len
        px, py = -uy * label_side, ux * label_side
        dist_from_diamond = min(32.0, seg_len * 0.35)
        lx = dx + ux * dist_from_diamond + px * 17.0
        ly = dy + uy * dist_from_diamond + py * 17.0
        parts.append(
            f'<text x="{lx:.1f}" y="{ly + 5:.1f}" text-anchor="middle" '
            f'font-family="{FONT_FAMILY}" font-size="16" font-weight="800" fill="#0F172A" '
            'paint-order="stroke" stroke="#FFFFFF" stroke-width="5" stroke-linejoin="round">'
            f'{esc(card)}</text>'
        )

    parts.append('<g id="relationship-edges">')
    for rel in relationships:
        draw_participation_edge(
            entities[rel.left_entity],
            rel,
            rel.left_total,
            rel.left_card,
            rel.left_label_side,
        )
        draw_participation_edge(
            entities[rel.right_entity],
            rel,
            rel.right_total,
            rel.right_card,
            rel.right_label_side,
        )
    parts.append("</g>")

    # Layer 3: Entity Rectangles
    parts.append('<g id="entities">')
    for ent in entities.values():
        x0 = ent.cx - ent.w / 2.0
        y0 = ent.cy - ent.h / 2.0
        parts.append(
            f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{ent.w:.1f}" height="{ent.h:.1f}" '
            'rx="3" fill="#F1F5F9" stroke="#0F172A" stroke-width="2.6"/>'
        )
        parts.append(
            f'<text x="{ent.cx:.1f}" y="{ent.cy + 5.5:.1f}" text-anchor="middle" '
            f'font-family="{FONT_FAMILY}" font-size="16.5" font-weight="700" fill="#0F172A">'
            f'{esc(ent.name)}</text>'
        )
    parts.append("</g>")

    # Layer 4: Relationship Diamonds
    parts.append('<g id="relationships">')
    for rel in relationships:
        pts = (
            f"{rel.cx:.1f},{rel.cy - rel.rh:.1f} "
            f"{rel.cx + rel.rw:.1f},{rel.cy:.1f} "
            f"{rel.cx:.1f},{rel.cy + rel.rh:.1f} "
            f"{rel.cx - rel.rw:.1f},{rel.cy:.1f}"
        )
        parts.append(
            f'<polygon points="{pts}" fill="#FFFFFF" stroke="#0F172A" stroke-width="2.2"/>'
        )
        parts.append(
            f'<text x="{rel.cx:.1f}" y="{rel.cy + 4.5:.1f}" text-anchor="middle" '
            f'font-family="{FONT_FAMILY}" font-size="13.5" font-weight="700" fill="#0F172A">'
            f'{esc(rel.name)}</text>'
        )
    parts.append("</g>")

    # Layer 5: Attribute Ovals
    def draw_oval(label: str, is_pk: bool, ax: float, ay: float) -> None:
        ow = oval_width(label)
        oh = 34.0
        fill = "#FEFCE8" if is_pk else "#FFFFFF"
        sw = "2.1" if is_pk else "1.6"
        parts.append(
            f'<ellipse cx="{ax:.1f}" cy="{ay:.1f}" rx="{ow / 2.0:.1f}" ry="{oh / 2.0:.1f}" '
            f'fill="{fill}" stroke="#0F172A" stroke-width="{sw}"/>'
        )
        text_y = ay + 4.5
        weight = "700" if is_pk else "500"
        parts.append(
            f'<text x="{ax:.1f}" y="{text_y:.1f}" text-anchor="middle" '
            f'font-family="{FONT_FAMILY}" font-size="13" font-weight="{weight}" fill="#0F172A">'
            f'{esc(label)}</text>'
        )
        if is_pk:
            ul_half = max(24.0, len(label) * 3.65)
            ul_y = text_y + 3.0
            parts.append(
                f'<line x1="{ax - ul_half:.1f}" y1="{ul_y:.1f}" '
                f'x2="{ax + ul_half:.1f}" y2="{ul_y:.1f}" '
                'stroke="#0F172A" stroke-width="1.5"/>'
            )

    parts.append('<g id="attributes">')
    for ent in entities.values():
        for attr_name, is_pk, ax, ay in ent.attrs:
            draw_oval(attr_name, is_pk, ax, ay)
    for rel in relationships:
        for attr_name, is_pk, ax, ay in rel.attrs:
            draw_oval(attr_name, is_pk, ax, ay)
    parts.append("</g>")

    parts.append("</svg>")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Diagram 2: Elmasri & Navathe ER-to-Relational Schema Mapping
# ---------------------------------------------------------------------------

@dataclass
class ColSpec:
    name: str
    is_pk: bool = False
    is_fk: bool = False


@dataclass
class TableSpec:
    name: str
    cols: list[ColSpec]


@dataclass
class FKArrow:
    src_table: str
    src_col: str
    dst_table: str
    dst_col: str
    lane_x: float
    color: str
    entry_slot: int


def col_cell_width(col: ColSpec) -> float:
    base = len(col.name) * 8.1 + 26.0
    if col.is_pk and col.is_fk:
        return max(124.0, base)
    if col.is_fk or col.is_pk:
        return max(112.0, base)
    return max(100.0, base)


def build_er_mapping_svg() -> str:
    tables: list[TableSpec] = [
        TableSpec(
            "Product",
            [
                ColSpec("product_id", is_pk=True),
                ColSpec("name"),
                ColSpec("category"),
                ColSpec("unit"),
                ColSpec("shelf_life_days"),
                ColSpec("selling_price"),
            ],
        ),
        TableSpec(
            "Supplier",
            [
                ColSpec("supplier_id", is_pk=True),
                ColSpec("name"),
                ColSpec("location"),
                ColSpec("license_no"),
                ColSpec("license_valid_until"),
                ColSpec("lead_time_days"),
                ColSpec("status"),
            ],
        ),
        TableSpec(
            "SupplierProduct",
            [
                ColSpec("supplier_id", is_pk=True, is_fk=True),
                ColSpec("product_id", is_pk=True, is_fk=True),
                ColSpec("agreed_price"),
                ColSpec("moq"),
                ColSpec("lead_time_days"),
            ],
        ),
        TableSpec(
            "PurchaseOrder",
            [
                ColSpec("po_id", is_pk=True),
                ColSpec("supplier_id", is_fk=True),
                ColSpec("order_date"),
                ColSpec("expected_date"),
                ColSpec("status"),
            ],
        ),
        TableSpec(
            "PurchaseOrderItem",
            [
                ColSpec("po_item_id", is_pk=True),
                ColSpec("po_id", is_fk=True),
                ColSpec("product_id", is_fk=True),
                ColSpec("quantity_ordered"),
                ColSpec("quantity_received"),
                ColSpec("unit_price"),
            ],
        ),
        TableSpec(
            "StockBatch",
            [
                ColSpec("batch_id", is_pk=True),
                ColSpec("product_id", is_fk=True),
                ColSpec("po_item_id", is_fk=True),
                ColSpec("received_on"),
                ColSpec("expiry_date"),
                ColSpec("quantity_received"),
                ColSpec("quantity_rejected"),
                ColSpec("quantity_remaining"),
                ColSpec("unit_cost"),
                ColSpec("quality_grade"),
            ],
        ),
        TableSpec(
            "WastageLog",
            [
                ColSpec("wastage_id", is_pk=True),
                ColSpec("batch_id", is_fk=True),
                ColSpec("quantity"),
                ColSpec("reason"),
                ColSpec("logged_at"),
            ],
        ),
        TableSpec(
            "Sale",
            [
                ColSpec("sale_id", is_pk=True),
                ColSpec("payment_mode"),
                ColSpec("sold_at"),
            ],
        ),
        TableSpec(
            "SaleItem",
            [
                ColSpec("sale_item_id", is_pk=True),
                ColSpec("sale_id", is_fk=True),
                ColSpec("batch_id", is_fk=True),
                ColSpec("quantity"),
                ColSpec("unit_price"),
            ],
        ),
        TableSpec(
            "DemandForecast",
            [
                ColSpec("forecast_id", is_pk=True),
                ColSpec("product_id", is_fk=True),
                ColSpec("target_date"),
                ColSpec("model_name"),
                ColSpec("predicted_qty"),
                ColSpec("run_ref"),
            ],
        ),
        TableSpec(
            "ReorderSuggestion",
            [
                ColSpec("suggestion_id", is_pk=True),
                ColSpec("product_id", is_fk=True),
                ColSpec("supplier_id", is_fk=True),
                ColSpec("po_id", is_fk=True),
                ColSpec("suggested_qty"),
                ColSpec("status"),
                ColSpec("decided_at"),
            ],
        ),
    ]

    table_x = 540.0
    start_y = 114.0
    slot_h = 128.0
    row_h = 52.0
    title_offset = 24.0

    cell_boxes: dict[tuple[str, str], tuple[float, float, float, float]] = {}
    table_boxes: dict[str, tuple[float, float, float, float]] = {}

    for idx, tbl in enumerate(tables):
        slot_y = start_y + idx * slot_h
        box_y = slot_y + title_offset
        cur_x = table_x
        for col in tbl.cols:
            cw = col_cell_width(col)
            cell_boxes[(tbl.name, col.name)] = (cur_x, box_y, cw, row_h)
            cur_x += cw
        table_boxes[tbl.name] = (table_x, box_y, cur_x - table_x, row_h)

    c_prod = "#1D4ED8"
    c_supp = "#0F766E"
    c_po = "#6D28D9"
    c_poi = "#B45309"
    c_batch = "#BE123C"
    c_sale = "#334155"

    arrows: list[FKArrow] = [
        FKArrow("ReorderSuggestion", "product_id", "Product", "product_id", 76, c_prod, 0),
        FKArrow("DemandForecast", "product_id", "Product", "product_id", 102, c_prod, 1),
        FKArrow("StockBatch", "product_id", "Product", "product_id", 128, c_prod, 2),
        FKArrow("PurchaseOrderItem", "product_id", "Product", "product_id", 154, c_prod, 3),
        FKArrow("SupplierProduct", "product_id", "Product", "product_id", 180, c_prod, 4),
        FKArrow("ReorderSuggestion", "supplier_id", "Supplier", "supplier_id", 224, c_supp, 0),
        FKArrow("PurchaseOrder", "supplier_id", "Supplier", "supplier_id", 250, c_supp, 1),
        FKArrow("SupplierProduct", "supplier_id", "Supplier", "supplier_id", 276, c_supp, 2),
        FKArrow("ReorderSuggestion", "po_id", "PurchaseOrder", "po_id", 320, c_po, 0),
        FKArrow("PurchaseOrderItem", "po_id", "PurchaseOrder", "po_id", 348, c_po, 1),
        FKArrow("StockBatch", "po_item_id", "PurchaseOrderItem", "po_item_id", 392, c_poi, 0),
        FKArrow("SaleItem", "batch_id", "StockBatch", "batch_id", 434, c_batch, 0),
        FKArrow("WastageLog", "batch_id", "StockBatch", "batch_id", 462, c_batch, 1),
        FKArrow("SaleItem", "sale_id", "Sale", "sale_id", 500, c_sale, 0),
    ]

    src_fk_order: dict[tuple[str, str], int] = {}
    for tbl in tables:
        fk_cols = [c.name for c in tbl.cols if c.is_fk]
        for rank, cname in enumerate(fk_cols):
            src_fk_order[(tbl.name, cname)] = rank

    dst_counts: dict[tuple[str, str], int] = {}
    for arr in arrows:
        key = (arr.dst_table, arr.dst_col)
        dst_counts[key] = dst_counts.get(key, 0) + 1

    paths: list[tuple[FKArrow, list[tuple[float, float]]]] = []
    for arr in arrows:
        sx0, sy0, sw, sh = cell_boxes[(arr.src_table, arr.src_col)]
        tx0, ty0, tw, th = cell_boxes[(arr.dst_table, arr.dst_col)]

        rank = src_fk_order[(arr.src_table, arr.src_col)]
        sx = sx0 + sw / 2.0
        sy = sy0 + sh
        y_drop = sy + 12.0 + rank * 11.5

        total_in = dst_counts[(arr.dst_table, arr.dst_col)]
        if total_in == 1:
            ty = ty0 + th / 2.0
        else:
            margin = 7.0
            span = th - 2 * margin
            ty = ty0 + margin + (arr.entry_slot / (total_in - 1)) * span
        tx = tx0

        pts = [
            (sx, sy),
            (sx, y_drop),
            (arr.lane_x, y_drop),
            (arr.lane_x, ty),
            (tx, ty),
        ]
        paths.append((arr, pts))

    vertical_segs: list[tuple[int, float, float, float]] = []
    for p_idx, (_, pts) in enumerate(paths):
        for i in range(len(pts) - 1):
            x1, y1 = pts[i]
            x2, y2 = pts[i + 1]
            if abs(x1 - x2) < 1e-6 and abs(y1 - y2) > 1e-6:
                vertical_segs.append((p_idx, x1, min(y1, y2), max(y1, y2)))

    def build_path_d_with_hops(p_idx: int, pts: list[tuple[float, float]]) -> str:
        cmds = [f"M {pts[0][0]:.1f} {pts[0][1]:.1f}"]
        hop_r = 5.0
        for i in range(len(pts) - 1):
            x1, y1 = pts[i]
            x2, y2 = pts[i + 1]
            if abs(y1 - y2) < 1e-6:
                x_min, x_max = min(x1, x2), max(x1, x2)
                crossings = sorted(
                    vx
                    for v_idx, vx, vy_min, vy_max in vertical_segs
                    if v_idx != p_idx
                    and (x_min + 6.0) < vx < (x_max - 6.0)
                    and (vy_min + 2.0) < y1 < (vy_max - 2.0)
                )
                if not crossings:
                    cmds.append(f"L {x2:.1f} {y2:.1f}")
                else:
                    going_left = x2 < x1
                    if going_left:
                        crossings.reverse()
                    for cx in crossings:
                        if going_left:
                            cmds.append(f"L {cx + hop_r:.1f} {y1:.1f}")
                            cmds.append(
                                f"A {hop_r:.1f} {hop_r:.1f} 0 0 1 {cx - hop_r:.1f} {y1:.1f}"
                            )
                        else:
                            cmds.append(f"L {cx - hop_r:.1f} {y1:.1f}")
                            cmds.append(
                                f"A {hop_r:.1f} {hop_r:.1f} 0 0 1 {cx + hop_r:.1f} {y1:.1f}"
                            )
                    cmds.append(f"L {x2:.1f} {y2:.1f}")
            else:
                cmds.append(f"L {x2:.1f} {y2:.1f}")
        return " ".join(cmds)

    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{CANVAS_W}" height="{CANVAS_H}" '
        f'viewBox="0 0 {CANVAS_W} {CANVAS_H}">',
        '<rect width="100%" height="100%" fill="#FFFFFF"/>',
        f'<rect x="20" y="20" width="{CANVAS_W - 40}" height="{CANVAS_H - 40}" '
        'rx="6" fill="none" stroke="#CBD5E1" stroke-width="1.5"/>',
        f'<text x="{CANVAS_W / 2}" y="58" text-anchor="middle" font-family="{FONT_FAMILY}" '
        'font-size="27" font-weight="700" fill="#0F172A">'
        'Grocery Store Inventory Management and Analysis System — ER-to-Relational Schema Mapping</text>',
        f'<text x="{CANVAS_W / 2}" y="84" text-anchor="middle" font-family="{FONT_FAMILY}" '
        'font-size="14" font-weight="500" fill="#475569">'
        '11 Normalized Relational Tables (3NF)  •  Underlined = Primary Key (PK)  •  '
        '(FK) = Foreign Key Reference  •  Arrows Point FK → Referenced PK</text>',
    ]

    marker_colors = {
        "prod": c_prod,
        "supp": c_supp,
        "po": c_po,
        "poi": c_poi,
        "batch": c_batch,
        "sale": c_sale,
    }
    color_to_id = {v: f"arrow_{k}" for k, v in marker_colors.items()}
    parts.append("<defs>")
    for mid, col in marker_colors.items():
        parts.append(
            f'<marker id="arrow_{mid}" viewBox="0 0 10 10" refX="9.2" refY="5" '
            'markerWidth="7.5" markerHeight="7.5" orient="auto">'
            f'<path d="M 0 1.2 L 10 5 L 0 8.8 z" fill="{col}"/>'
            "</marker>"
        )
    parts.append("</defs>")

    parts.append(
        '<g id="mapping-legend" transform="translate(1940, 138)">'
        '<rect x="0" y="0" width="405" height="330" rx="6" fill="#F8FAFC" stroke="#CBD5E1" stroke-width="1.4"/>'
        f'<text x="20" y="30" font-family="{FONT_FAMILY}" font-size="15.5" font-weight="700" fill="#0F172A">Schema Legend &amp; FK Targets</text>'
        '<line x1="20" y1="42" x2="385" y2="42" stroke="#CBD5E1" stroke-width="1.2"/>'
        '<rect x="20" y="56" width="84" height="28" fill="#FEFCE8" stroke="#0F172A" stroke-width="1.6"/>'
        f'<text x="62" y="74" text-anchor="middle" font-family="{MONO_FONT}" font-size="11.5" font-weight="700" fill="#0F172A">key_id</text>'
        '<line x1="36" y1="77" x2="88" y2="77" stroke="#0F172A" stroke-width="1.4"/>'
        f'<text x="116" y="75" font-family="{FONT_FAMILY}" font-size="13" font-weight="600" fill="#1E293B">Primary Key (PK)</text>'
        '<rect x="20" y="96" width="84" height="28" fill="#EFF6FF" stroke="#0F172A" stroke-width="1.4"/>'
        f'<text x="62" y="109" text-anchor="middle" font-family="{MONO_FONT}" font-size="11" font-weight="600" fill="#0F172A">col_id</text>'
        f'<text x="62" y="121" text-anchor="middle" font-family="{FONT_FAMILY}" font-size="10" font-weight="700" fill="#1D4ED8">(FK)</text>'
        f'<text x="116" y="114" font-family="{FONT_FAMILY}" font-size="13" font-weight="600" fill="#1E293B">Foreign Key (FK)</text>'
        '<line x1="20" y1="138" x2="385" y2="138" stroke="#CBD5E1" stroke-width="1.2"/>'
        f'<line x1="22" y1="162" x2="72" y2="162" stroke="{c_prod}" stroke-width="2.4" marker-end="url(#arrow_prod)"/>'
        f'<text x="84" y="167" font-family="{FONT_FAMILY}" font-size="13" font-weight="600" fill="#0F172A">→ Product (product_id) [5 FKs]</text>'
        f'<line x1="22" y1="190" x2="72" y2="190" stroke="{c_supp}" stroke-width="2.4" marker-end="url(#arrow_supp)"/>'
        f'<text x="84" y="195" font-family="{FONT_FAMILY}" font-size="13" font-weight="600" fill="#0F172A">→ Supplier (supplier_id) [3 FKs]</text>'
        f'<line x1="22" y1="218" x2="72" y2="218" stroke="{c_po}" stroke-width="2.4" marker-end="url(#arrow_po)"/>'
        f'<text x="84" y="223" font-family="{FONT_FAMILY}" font-size="13" font-weight="600" fill="#0F172A">→ PurchaseOrder (po_id) [2 FKs]</text>'
        f'<line x1="22" y1="246" x2="72" y2="246" stroke="{c_poi}" stroke-width="2.4" marker-end="url(#arrow_poi)"/>'
        f'<text x="84" y="251" font-family="{FONT_FAMILY}" font-size="13" font-weight="600" fill="#0F172A">→ PurchaseOrderItem (po_item_id) [1 FK]</text>'
        f'<line x1="22" y1="274" x2="72" y2="274" stroke="{c_batch}" stroke-width="2.4" marker-end="url(#arrow_batch)"/>'
        f'<text x="84" y="279" font-family="{FONT_FAMILY}" font-size="13" font-weight="600" fill="#0F172A">→ StockBatch (batch_id) [2 FKs]</text>'
        f'<line x1="22" y1="302" x2="72" y2="302" stroke="{c_sale}" stroke-width="2.4" marker-end="url(#arrow_sale)"/>'
        f'<text x="84" y="307" font-family="{FONT_FAMILY}" font-size="13" font-weight="600" fill="#0F172A">→ Sale (sale_id) [1 FK]</text>'
        "</g>"
    )

    parts.append('<g id="tables">')
    for idx, tbl in enumerate(tables):
        tx, ty, tw, th = table_boxes[tbl.name]
        parts.append(
            f'<text x="{tx:.1f}" y="{ty - 7:.1f}" font-family="{FONT_FAMILY}" '
            'font-size="15.5" font-weight="700" fill="#0F172A">'
            f'{idx + 1}. {esc(tbl.name)}</text>'
        )
        for col in tbl.cols:
            cx, cy, cw, ch = cell_boxes[(tbl.name, col.name)]
            if col.is_pk and col.is_fk:
                fill = "#FEF3C7"
            elif col.is_pk:
                fill = "#FEFCE8"
            elif col.is_fk:
                fill = "#EFF6FF"
            else:
                fill = "#FFFFFF"
            parts.append(
                f'<rect x="{cx:.1f}" y="{cy:.1f}" width="{cw:.1f}" height="{ch:.1f}" '
                f'fill="{fill}" stroke="#1E293B" stroke-width="1.8"/>'
            )
            mid_x = cx + cw / 2.0
            if col.is_fk:
                name_y = cy + 22.0
                weight = "700" if col.is_pk else "600"
                parts.append(
                    f'<text x="{mid_x:.1f}" y="{name_y:.1f}" text-anchor="middle" '
                    f'font-family="{MONO_FONT}" font-size="12" font-weight="{weight}" '
                    f'fill="#0F172A">{esc(col.name)}</text>'
                )
                if col.is_pk:
                    ul_half = len(col.name) * 3.55
                    parts.append(
                        f'<line x1="{mid_x - ul_half:.1f}" y1="{name_y + 2.8:.1f}" '
                        f'x2="{mid_x + ul_half:.1f}" y2="{name_y + 2.8:.1f}" '
                        'stroke="#0F172A" stroke-width="1.4"/>'
                    )
                tag = "(PK, FK)" if col.is_pk else "(FK)"
                tag_col = "#92400E" if col.is_pk else "#1D4ED8"
                parts.append(
                    f'<text x="{mid_x:.1f}" y="{cy + 40.5:.1f}" text-anchor="middle" '
                    f'font-family="{FONT_FAMILY}" font-size="10.5" font-weight="700" '
                    f'fill="{tag_col}">{tag}</text>'
                )
            else:
                name_y = cy + 30.5
                weight = "700" if col.is_pk else "500"
                parts.append(
                    f'<text x="{mid_x:.1f}" y="{name_y:.1f}" text-anchor="middle" '
                    f'font-family="{MONO_FONT}" font-size="12" font-weight="{weight}" '
                    f'fill="#0F172A">{esc(col.name)}</text>'
                )
                if col.is_pk:
                    ul_half = len(col.name) * 3.55
                    parts.append(
                        f'<line x1="{mid_x - ul_half:.1f}" y1="{name_y + 3.0:.1f}" '
                        f'x2="{mid_x + ul_half:.1f}" y2="{name_y + 3.0:.1f}" '
                        'stroke="#0F172A" stroke-width="1.5"/>'
                    )
        parts.append(
            f'<rect x="{tx:.1f}" y="{ty:.1f}" width="{tw:.1f}" height="{th:.1f}" '
            'fill="none" stroke="#0F172A" stroke-width="2.4"/>'
        )
    parts.append("</g>")

    parts.append('<g id="fk-arrows">')
    for p_idx, (arr, pts) in enumerate(paths):
        d = build_path_d_with_hops(p_idx, pts)
        mid = color_to_id[arr.color]
        sx, sy = pts[0]
        parts.append(
            f'<circle cx="{sx:.1f}" cy="{sy:.1f}" r="3.2" fill="{arr.color}"/>'
        )
        parts.append(
            f'<path d="{d}" fill="none" stroke="{arr.color}" stroke-width="2.1" '
            f'stroke-linejoin="round" marker-end="url(#{mid})"/>'
        )
    parts.append("</g>")

    parts.append("</svg>")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Entry Point
# ---------------------------------------------------------------------------

def main() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    docs_dir = repo_root / "docs"
    docs_dir.mkdir(parents=True, exist_ok=True)

    er_png = docs_dir / "er_diagram.png"
    mapping_png = docs_dir / "er_mapping.png"

    er_svg = build_er_diagram_svg()
    render_svg_to_png(er_svg, er_png)
    w1, h1, dpi1 = read_png_info(er_png)
    print(f"Generated {er_png} ({w1}x{h1}, {dpi1} DPI, {er_png.stat().st_size:,} bytes)")

    mapping_svg = build_er_mapping_svg()
    render_svg_to_png(mapping_svg, mapping_png)
    w2, h2, dpi2 = read_png_info(mapping_png)
    print(f"Generated {mapping_png} ({w2}x{h2}, {dpi2} DPI, {mapping_png.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
