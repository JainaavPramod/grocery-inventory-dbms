#!/usr/bin/env python3
"""Generate print-ready A4 Landscape 600 DPI (7016x4961) DFDs.

Outputs:
  - docs/dfd_level0.png  (Level 0 DFD — Context Diagram)
  - docs/dfd_level1.png  (Level 1 DFD — System Overview)
  - docs/dfd_level2.png  (Level 2 DFD — Detailed Sub-Process Decomposition)

Each diagram is constructed as a precision-routed, XML-validated vector SVG
(viewBox 3508 x 2480.5 -> exact 1:2 scale to 7016 x 4961 px) on a pure white
background, rasterized via headless Google Chrome (or cairosvg fallback), and
tagged with a 600 DPI (23622 ppm) PNG pHYs metadata chunk.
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
from dataclasses import dataclass
from pathlib import Path

OUT_W = 7016
OUT_H = 4961
VIEW_W = 3508.0
VIEW_H = 2480.5
DPI_600_PPM = 23622  # round(600 / 0.0254) -> 23622 * 0.0254 = 599.9988 (~600.000 DPI)

FONT_FAMILY = "'Helvetica Neue', Helvetica, Arial, 'DejaVu Sans', sans-serif"

CHROME_PATHS = [
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    shutil.which("google-chrome") or "",
    shutil.which("chromium") or "",
]


# ---------------------------------------------------------------------------
# PNG 600-DPI Metadata Helper & SVG-to-PNG Renderer
# ---------------------------------------------------------------------------


def set_png_dpi(png_path: Path, ppm: int = DPI_600_PPM) -> None:
    """Insert or replace the PNG pHYs chunk so metadata reports 600 DPI."""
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

    phys_data = struct.pack(">IIB", ppm, ppm, 1)  # unit 1 = meters
    new_chunks = [chunks[0], (b"pHYs", phys_data)] + chunks[1:]

    out = bytearray(signature)
    for ctype, cdata in new_chunks:
        out.extend(struct.pack(">I", len(cdata)))
        out.extend(ctype)
        out.extend(cdata)
        crc = zlib.crc32(ctype + cdata) & 0xFFFFFFFF
        out.extend(struct.pack(">I", crc))
    png_path.write_bytes(bytes(out))


def read_png_info(png_path: Path) -> tuple[int, int, float]:
    """Return (width, height, dpi) from PNG IHDR and pHYs chunks."""
    data = png_path.read_bytes()
    pos = 8
    w = h = 0
    dpi = 0.0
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
                dpi = ppm_x * 0.0254
    return w, h, dpi


def render_svg_to_png(svg_content: str, out_png: Path) -> None:
    """Validate SVG XML and render cleanly to 7016x4961 @ 600 DPI PNG."""
    ET.fromstring(svg_content)
    out_png.parent.mkdir(parents=True, exist_ok=True)
    chrome_bin = next((p for p in CHROME_PATHS if p and os.path.exists(p)), None)

    if chrome_bin:
        with tempfile.TemporaryDirectory(prefix="dfd_render_") as tmpdir:
            tmp = Path(tmpdir)
            html_file = tmp / "canvas.html"
            profile_dir = tmp / "chrome_profile"
            profile_dir.mkdir()
            html_doc = (
                "<!DOCTYPE html>\n"
                "<html><head><meta charset='utf-8'>"
                "<style>"
                f"html, body {{ margin: 0; padding: 0; width: {OUT_W}px; height: {OUT_H}px; "
                "overflow: hidden; background: #FFFFFF; font-size: 0; }}"
                f"svg {{ display: block; width: {OUT_W}px; height: {OUT_H}px; }}"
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
                f"--window-size={OUT_W},{OUT_H}",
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
        set_png_dpi(out_png, DPI_600_PPM)
        return

    try:
        import cairosvg  # type: ignore

        cairosvg.svg2png(
            bytestring=svg_content.encode("utf-8"),
            write_to=str(out_png),
            output_width=OUT_W,
            output_height=OUT_H,
        )
        set_png_dpi(out_png, DPI_600_PPM)
        return
    except ImportError as exc:
        raise RuntimeError(
            "Neither Google Chrome nor cairosvg is available to render SVG to PNG."
        ) from exc


# ---------------------------------------------------------------------------
# Primitives, Text Metrics, Smooth Orthogonal Routing & Overlap Checking
# ---------------------------------------------------------------------------


def esc(text: str) -> str:
    return html.escape(text, quote=True)


def estimate_text_width(text: str, font_size: float, bold: bool = False) -> float:
    """Conservative pixel-width estimate for Helvetica Neue / Arial sans-serif."""
    w = 0.0
    scale = 1.07 if bold else 1.0
    for ch in text:
        if ch in "ilIj.,:;!'| ":
            w += 0.30
        elif ch in "ftjr()[]{}/\\-":
            w += 0.36
        elif ch in "mwMW@%":
            w += 0.85
        elif ch.isupper() or ch in "&+<>":
            w += 0.70
        else:
            w += 0.54
    return w * font_size * scale


@dataclass
class Box:
    name: str
    x: float
    y: float
    w: float
    h: float

    @property
    def right(self) -> float:
        return self.x + self.w

    @property
    def bottom(self) -> float:
        return self.y + self.h

    @property
    def cx(self) -> float:
        return self.x + self.w / 2.0

    @property
    def cy(self) -> float:
        return self.y + self.h / 2.0


def boxes_overlap(a: Box, b: Box, pad: float = 0.0) -> bool:
    return not (
        a.right + pad <= b.x
        or b.right + pad <= a.x
        or a.bottom + pad <= b.y
        or b.bottom + pad <= a.y
    )


def ortho_seg_intersects_box(
    p1: tuple[float, float], p2: tuple[float, float], box: Box, inset: float = 0.0
) -> bool:
    """Check if an axis-aligned segment intersects the interior of a box."""
    x1, y1 = p1
    x2, y2 = p2
    bx0 = box.x + inset
    bx1 = box.right - inset
    by0 = box.y + inset
    by1 = box.bottom - inset
    if bx0 >= bx1 or by0 >= by1:
        return False

    if abs(y1 - y2) < 1e-6:  # horizontal
        sx0, sx1 = min(x1, x2), max(x1, x2)
        return by0 < y1 < by1 and sx1 > bx0 and sx0 < bx1
    if abs(x1 - x2) < 1e-6:  # vertical
        sy0, sy1 = min(y1, y2), max(y1, y2)
        return bx0 < x1 < bx1 and sy1 > by0 and sy0 < by1
    return False


def point_on_box_border(pt: tuple[float, float], box: Box, tol: float = 4.0) -> bool:
    """Return True if pt lies along any edge of box within tolerance."""
    px, py = pt
    on_vert = (abs(px - box.x) <= tol or abs(px - box.right) <= tol) and (
        box.y - tol <= py <= box.bottom + tol
    )
    on_horiz = (abs(py - box.y) <= tol or abs(py - box.bottom) <= tol) and (
        box.x - tol <= px <= box.right + tol
    )
    return on_vert or on_horiz


def trim_flow_endpoints_from_borders(
    pts: list[tuple[float, float]],
    node_boxes: list[Box],
    trim_dist: float = 1.8,
) -> list[tuple[float, float]]:
    """Pull start/end points back slightly from node borders so arrowheads never clip."""
    if len(pts) < 2:
        return pts
    out = list(pts)

    # Pull back start point if it touches any node border
    if any(point_on_box_border(out[0], b) for b in node_boxes):
        dx = out[1][0] - out[0][0]
        dy = out[1][1] - out[0][1]
        seg_len = math.hypot(dx, dy)
        if seg_len > trim_dist * 2.0:
            out[0] = (
                out[0][0] + (dx / seg_len) * trim_dist,
                out[0][1] + (dy / seg_len) * trim_dist,
            )

    # Pull back end point if it touches any node border
    if any(point_on_box_border(out[-1], b) for b in node_boxes):
        dx = out[-1][0] - out[-2][0]
        dy = out[-1][1] - out[-2][1]
        seg_len = math.hypot(dx, dy)
        if seg_len > trim_dist * 2.0:
            out[-1] = (
                out[-1][0] - (dx / seg_len) * trim_dist,
                out[-1][1] - (dy / seg_len) * trim_dist,
            )

    return out


@dataclass
class ExternalEntity:
    id: str
    lines: list[str]
    cx: float
    cy: float
    w: float
    h: float
    font_size: float = 28.0

    def box(self) -> Box:
        return Box(
            f"Entity:{self.id}",
            self.cx - self.w / 2.0,
            self.cy - self.h / 2.0,
            self.w,
            self.h,
        )


@dataclass
class ProcessNode:
    num: str
    lines: list[str]
    cx: float
    cy: float
    w: float
    h: float
    header_h: float = 44.0
    num_font_size: float = 24.0
    name_font_size: float = 24.0
    tint: str = "#EFF6FF"

    def box(self) -> Box:
        return Box(
            f"Process:{self.num}",
            self.cx - self.w / 2.0,
            self.cy - self.h / 2.0,
            self.w,
            self.h,
        )


@dataclass
class DataStore:
    id: str
    lines: list[str]
    cx: float
    cy: float
    w: float
    h: float
    id_w: float = 64.0
    font_size: float = 22.0
    id_tint: str = "#FEF3C7"
    body_tint: str = "#FFFBEB"

    def box(self) -> Box:
        return Box(
            f"Store:{self.id}",
            self.cx - self.w / 2.0,
            self.cy - self.h / 2.0,
            self.w,
            self.h,
        )


@dataclass
class ModuleZone:
    title: str
    x: float
    y: float
    w: float
    h: float
    accent: str = "#64748B"
    fill: str = "#F8FAFC"

    def badge_box(self) -> Box:
        badge_w = estimate_text_width(self.title, 22.0, bold=True) + 34.0
        return Box(
            f"ModuleBadge:{self.title}", self.x + 22.0, self.y - 20.0, badge_w, 38.0
        )


@dataclass
class DataFlow:
    pts: list[tuple[float, float]]
    lines: list[str]
    label_pos: tuple[float, float]
    bidir: bool = False
    color: str = "#1E293B"
    font_size: float = 21.0
    stroke_width: float = 2.8
    pill_border: str = "#CBD5E1"
    no_hops: bool = False
    dashed: bool = False

    def label_box(self) -> Box:
        if not self.lines:
            return Box("Label:empty", -9999, -9999, 0, 0)
        line_h = self.font_size * 1.24
        max_tw = max(
            estimate_text_width(ln, self.font_size, bold=True) for ln in self.lines
        )
        pad_x = 18.0
        pad_y = 10.0
        pw = max_tw + 2 * pad_x
        ph = len(self.lines) * line_h + 2 * pad_y - (line_h - self.font_size) * 0.45
        lx, ly = self.label_pos
        return Box(
            f"Label:{' '.join(self.lines)}",
            lx - pw / 2.0,
            ly - ph / 2.0,
            pw,
            ph,
        )


def build_smooth_orthogonal_path(
    p_idx: int,
    pts: list[tuple[float, float]],
    vertical_segs: list[tuple[int, float, float, float]],
    corner_r: float = 14.0,
    hop_r: float = 7.0,
    enable_hops: bool = True,
) -> str:
    """Build rounded orthogonal SVG path with optional arc hops over vertical crossings."""
    if len(pts) < 2:
        return ""

    cmds: list[str] = [f"M {pts[0][0]:.1f} {pts[0][1]:.1f}"]

    for i in range(len(pts) - 1):
        x1, y1 = pts[i]
        x2, y2 = pts[i + 1]
        dx = x2 - x1
        dy = y2 - y1
        seg_len = math.hypot(dx, dy)
        if seg_len < 1e-6:
            continue

        trim_start = 0.0
        if i > 0:
            px, py = pts[i - 1]
            prev_len = math.hypot(x1 - px, y1 - py)
            trim_start = min(corner_r, seg_len * 0.4, prev_len * 0.4)

        trim_end = 0.0
        if i < len(pts) - 2:
            nx, ny = pts[i + 2]
            next_len = math.hypot(nx - x2, ny - y2)
            trim_end = min(corner_r, seg_len * 0.4, next_len * 0.4)

        ux, uy = dx / seg_len, dy / seg_len
        sx = x1 + ux * trim_start
        sy = y1 + uy * trim_start
        ex = x2 - ux * trim_end
        ey = y2 - uy * trim_end

        if i > 0 and trim_start > 0.5:
            cmds.append(f"Q {x1:.1f} {y1:.1f} {sx:.1f} {sy:.1f}")

        is_horiz = abs(dy) < 1e-6 and abs(dx) > 1e-6
        if enable_hops and is_horiz:
            x_min = min(sx, ex)
            x_max = max(sx, ex)
            crossings = sorted(
                vx
                for v_idx, vx, vy_min, vy_max in vertical_segs
                if v_idx != p_idx
                and (x_min + hop_r + 3.0) < vx < (x_max - hop_r - 3.0)
                and (vy_min + 3.0) < y1 < (vy_max - 3.0)
            )
            dedup: list[float] = []
            for cx in crossings:
                if not dedup or abs(cx - dedup[-1]) > hop_r * 2.6:
                    dedup.append(cx)
            if dedup:
                going_left = ex < sx
                if going_left:
                    dedup.reverse()
                for cx in dedup:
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
        cmds.append(f"L {ex:.1f} {ey:.1f}")

    return " ".join(cmds)


def validate_diagram_layout(
    diagram_name: str,
    entities: list[ExternalEntity],
    processes: list[ProcessNode],
    stores: list[DataStore],
    flows: list[DataFlow],
    modules: list[ModuleZone] | None = None,
) -> None:
    """Assert zero overlaps, zero clipped text, and clean segment clearance."""
    modules = modules or []
    node_boxes = (
        [e.box() for e in entities]
        + [p.box() for p in processes]
        + [s.box() for s in stores]
    )
    badge_boxes = [m.badge_box() for m in modules]
    label_boxes = [(idx, f.label_box()) for idx, f in enumerate(flows) if f.lines]
    safe_bounds = Box("CanvasSafe", 46.0, 165.0, VIEW_W - 92.0, VIEW_H - 275.0)

    issues: list[str] = []

    for nb in node_boxes:
        if (
            nb.x < safe_bounds.x
            or nb.right > safe_bounds.right
            or nb.y < safe_bounds.y
            or nb.bottom > safe_bounds.bottom
        ):
            issues.append(f"Node out of safe bounds: {nb}")

    for _, lb in label_boxes:
        if (
            lb.x < safe_bounds.x
            or lb.right > safe_bounds.right
            or lb.y < safe_bounds.y
            or lb.bottom > safe_bounds.bottom
        ):
            issues.append(f"Label out of safe bounds: {lb}")

    for i in range(len(node_boxes)):
        for j in range(i + 1, len(node_boxes)):
            if boxes_overlap(node_boxes[i], node_boxes[j], pad=10.0):
                issues.append(
                    f"Node overlap: {node_boxes[i].name} vs {node_boxes[j].name}"
                )

    for _, lb in label_boxes:
        for nb in node_boxes:
            if boxes_overlap(lb, nb, pad=4.0):
                issues.append(f"Label overlaps node: {lb.name} vs {nb.name}")
        for bb in badge_boxes:
            if boxes_overlap(lb, bb, pad=4.0):
                issues.append(f"Label overlaps module badge: {lb.name} vs {bb.name}")

    for i in range(len(label_boxes)):
        for j in range(i + 1, len(label_boxes)):
            if boxes_overlap(label_boxes[i][1], label_boxes[j][1], pad=4.0):
                issues.append(
                    f"Label overlap: {label_boxes[i][1].name} vs {label_boxes[j][1].name}"
                )

    # Check flow segments do not run through interior of any node, label, or badge
    for f_idx, flow in enumerate(flows):
        for s_idx in range(len(flow.pts) - 1):
            p1, p2 = flow.pts[s_idx], flow.pts[s_idx + 1]
            for nb in node_boxes:
                if ortho_seg_intersects_box(p1, p2, nb, inset=6.0):
                    issues.append(
                        f"Flow {f_idx} ({' '.join(flow.lines)}) cuts through {nb.name} "
                        f"on segment {p1}->{p2}"
                    )
            for l_idx, lb in label_boxes:
                if l_idx != f_idx and ortho_seg_intersects_box(p1, p2, lb, inset=2.0):
                    issues.append(
                        f"Flow {f_idx} ({' '.join(flow.lines)}) passes behind {lb.name} "
                        f"on segment {p1}->{p2}"
                    )
            for bb in badge_boxes:
                if ortho_seg_intersects_box(p1, p2, bb, inset=2.0):
                    issues.append(
                        f"Flow {f_idx} ({' '.join(flow.lines)}) cuts through {bb.name} "
                        f"on segment {p1}->{p2}"
                    )

    # Check text fits inside node widths cleanly
    for e in entities:
        for ln in e.lines:
            tw = estimate_text_width(ln, e.font_size, bold=True)
            if tw > e.w - 22.0:
                issues.append(
                    f"Text too wide in {e.id}: '{ln}' est={tw:.1f} > w={e.w - 22.0:.1f}"
                )
    for p in processes:
        for ln in p.lines:
            tw = estimate_text_width(ln, p.name_font_size, bold=True)
            if tw > p.w - 24.0:
                issues.append(
                    f"Text too wide in Process {p.num}: '{ln}' est={tw:.1f} > w={p.w - 24.0:.1f}"
                )
    for s in stores:
        body_w = s.w - s.id_w
        for ln in s.lines:
            tw = estimate_text_width(ln, s.font_size, bold=True)
            if tw > body_w - 18.0:
                issues.append(
                    f"Text too wide in Store {s.id}: '{ln}' est={tw:.1f} > w={body_w - 18.0:.1f}"
                )

    if issues:
        joined = "\n  - ".join(issues)
        raise AssertionError(
            f"Layout validation failed for {diagram_name}:\n  - {joined}"
        )


# ---------------------------------------------------------------------------
# SVG Assembler
# ---------------------------------------------------------------------------


def render_dfd_svg(
    diagram_name: str,
    title: str,
    subtitle: str,
    entities: list[ExternalEntity],
    processes: list[ProcessNode],
    stores: list[DataStore],
    flows: list[DataFlow],
    modules: list[ModuleZone] | None = None,
    extra_svg_under_flows: list[str] | None = None,
    include_module_legend: bool = False,
    include_bidir_legend: bool = True,
) -> str:
    validate_diagram_layout(diagram_name, entities, processes, stores, flows, modules)
    modules = modules or []
    extra_svg_under_flows = extra_svg_under_flows or []
    node_boxes = (
        [e.box() for e in entities]
        + [p.box() for p in processes]
        + [s.box() for s in stores]
    )

    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{OUT_W}" height="{OUT_H}" '
        f'viewBox="0 0 {VIEW_W} {VIEW_H}">',
        '<rect width="100%" height="100%" fill="#FFFFFF"/>',
        f'<rect x="34" y="34" width="{VIEW_W - 68:.1f}" height="{VIEW_H - 68:.1f}" '
        'rx="14" fill="none" stroke="#CBD5E1" stroke-width="2.4"/>',
        f'<text x="{VIEW_W / 2:.1f}" y="102" text-anchor="middle" font-family="{FONT_FAMILY}" '
        f'font-size="46" font-weight="700" fill="#0F172A">{esc(title)}</text>',
        f'<text x="{VIEW_W / 2:.1f}" y="146" text-anchor="middle" font-family="{FONT_FAMILY}" '
        f'font-size="24" font-weight="500" fill="#475569">{esc(subtitle)}</text>',
    ]

    # Arrowhead definitions: refX=12.0 (_end) and refX=0.0 (_start) so tips kiss outer border cleanly
    unique_colors = sorted({f.color for f in flows} | {"#1E293B", "#0F172A"})
    color_ids = {col: f"arr_{idx}" for idx, col in enumerate(unique_colors)}
    parts.append("<defs>")
    parts.append(
        '<marker id="arr_legend_end" viewBox="0 0 12 12" refX="12.0" refY="6" '
        'markerWidth="8.2" markerHeight="8.2" orient="auto">'
        '<path d="M 0 1.2 L 12 6 L 0 10.8 z" fill="#1E293B"/></marker>'
    )
    parts.append(
        '<marker id="arr_legend_start" viewBox="0 0 12 12" refX="0.0" refY="6" '
        'markerWidth="8.2" markerHeight="8.2" orient="auto">'
        '<path d="M 12 1.2 L 0 6 L 12 10.8 z" fill="#1E293B"/></marker>'
    )
    for col, mid in color_ids.items():
        parts.append(
            f'<marker id="{mid}_end" viewBox="0 0 12 12" refX="12.0" refY="6" '
            'markerWidth="8.4" markerHeight="8.4" orient="auto">'
            f'<path d="M 0 1.2 L 12 6 L 0 10.8 z" fill="{col}"/>'
            "</marker>"
        )
        parts.append(
            f'<marker id="{mid}_start" viewBox="0 0 12 12" refX="0.0" refY="6" '
            'markerWidth="8.4" markerHeight="8.4" orient="auto">'
            f'<path d="M 12 1.2 L 0 6 L 12 10.8 z" fill="{col}"/>'
            "</marker>"
        )
    parts.append("</defs>")

    # Layer 1: Module Zones (Level 2)
    if modules:
        parts.append('<g id="module-zones">')
        for mod in modules:
            parts.append(
                f'<rect x="{mod.x:.1f}" y="{mod.y:.1f}" width="{mod.w:.1f}" height="{mod.h:.1f}" '
                f'rx="22" fill="{mod.fill}" stroke="{mod.accent}" stroke-width="2.6" '
                'stroke-dasharray="14 9"/>'
            )
            bb = mod.badge_box()
            parts.append(
                f'<rect x="{bb.x:.1f}" y="{bb.y:.1f}" width="{bb.w:.1f}" height="{bb.h:.1f}" '
                f'rx="10" fill="#FFFFFF" stroke="{mod.accent}" stroke-width="2.2"/>'
            )
            parts.append(
                f'<text x="{bb.cx:.1f}" y="{mod.y + 6:.1f}" '
                f'text-anchor="middle" font-family="{FONT_FAMILY}" font-size="22" '
                f'font-weight="700" fill="#0F172A">{esc(mod.title)}</text>'
            )
        parts.append("</g>")

    # Layer 2: External Entities
    parts.append('<g id="external-entities">')
    for ent in entities:
        x0 = ent.cx - ent.w / 2.0
        y0 = ent.cy - ent.h / 2.0
        parts.append(
            f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{ent.w:.1f}" height="{ent.h:.1f}" '
            'rx="4" fill="#F1F5F9" stroke="#0F172A" stroke-width="3.4"/>'
        )
        line_h = ent.font_size * 1.25
        total_h = (len(ent.lines) - 1) * line_h
        start_y = ent.cy - total_h / 2.0 + ent.font_size * 0.35
        for idx, ln in enumerate(ent.lines):
            parts.append(
                f'<text x="{ent.cx:.1f}" y="{start_y + idx * line_h:.1f}" '
                f'text-anchor="middle" font-family="{FONT_FAMILY}" font-size="{ent.font_size:.1f}" '
                f'font-weight="700" fill="#0F172A">{esc(ln)}</text>'
            )
    parts.append("</g>")

    # Layer 3: Processes (Rounded rectangles with horizontal divider)
    parts.append('<g id="processes">')
    for proc in processes:
        x0 = proc.cx - proc.w / 2.0
        y0 = proc.cy - proc.h / 2.0
        div_y = y0 + proc.header_h
        clip_id = f"clip_proc_{proc.num.replace('.', '_')}"
        parts.append(
            f'<defs><clipPath id="{clip_id}">'
            f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{proc.w:.1f}" height="{proc.h:.1f}" rx="24"/>'
            "</clipPath></defs>"
        )
        parts.append(f'<g clip-path="url(#{clip_id})">')
        parts.append(
            f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{proc.w:.1f}" height="{proc.header_h:.1f}" '
            f'fill="{proc.tint}"/>'
        )
        parts.append(
            f'<rect x="{x0:.1f}" y="{div_y:.1f}" width="{proc.w:.1f}" '
            f'height="{proc.h - proc.header_h:.1f}" fill="#FFFFFF"/>'
        )
        parts.append("</g>")
        parts.append(
            f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{proc.w:.1f}" height="{proc.h:.1f}" '
            'rx="24" fill="none" stroke="#0F172A" stroke-width="3.2"/>'
        )
        parts.append(
            f'<line x1="{x0:.1f}" y1="{div_y:.1f}" x2="{x0 + proc.w:.1f}" y2="{div_y:.1f}" '
            'stroke="#0F172A" stroke-width="2.6"/>'
        )
        parts.append(
            f'<text x="{proc.cx:.1f}" y="{y0 + proc.header_h * 0.67:.1f}" '
            f'text-anchor="middle" font-family="{FONT_FAMILY}" font-size="{proc.num_font_size:.1f}" '
            f'font-weight="700" fill="#1E3A8A">{esc(proc.num)}</text>'
        )
        body_cy = div_y + (proc.h - proc.header_h) / 2.0
        line_h = proc.name_font_size * 1.24
        total_h = (len(proc.lines) - 1) * line_h
        start_y = body_cy - total_h / 2.0 + proc.name_font_size * 0.35
        for idx, ln in enumerate(proc.lines):
            parts.append(
                f'<text x="{proc.cx:.1f}" y="{start_y + idx * line_h:.1f}" '
                f'text-anchor="middle" font-family="{FONT_FAMILY}" font-size="{proc.name_font_size:.1f}" '
                f'font-weight="700" fill="#0F172A">{esc(ln)}</text>'
            )
    parts.append("</g>")

    # Layer 4: Data Stores (Open-ended parallel horizontal bars with left ID box)
    parts.append('<g id="data-stores">')
    for ds in stores:
        x0 = ds.cx - ds.w / 2.0
        y0 = ds.cy - ds.h / 2.0
        x_div = x0 + ds.id_w
        x_end = x0 + ds.w
        y_bot = y0 + ds.h
        parts.append(
            f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{ds.id_w:.1f}" height="{ds.h:.1f}" '
            f'fill="{ds.id_tint}"/>'
        )
        parts.append(
            f'<rect x="{x_div:.1f}" y="{y0:.1f}" width="{ds.w - ds.id_w:.1f}" height="{ds.h:.1f}" '
            f'fill="{ds.body_tint}"/>'
        )
        parts.append(
            f'<path d="M {x_end:.1f} {y0:.1f} L {x0:.1f} {y0:.1f} L {x0:.1f} {y_bot:.1f} L {x_end:.1f} {y_bot:.1f}" '
            'fill="none" stroke="#0F172A" stroke-width="3.2" stroke-linecap="square"/>'
        )
        parts.append(
            f'<line x1="{x_div:.1f}" y1="{y0:.1f}" x2="{x_div:.1f}" y2="{y_bot:.1f}" '
            'stroke="#0F172A" stroke-width="2.8"/>'
        )
        parts.append(
            f'<text x="{x0 + ds.id_w / 2.0:.1f}" y="{ds.cy + ds.font_size * 0.36:.1f}" '
            f'text-anchor="middle" font-family="{FONT_FAMILY}" font-size="{ds.font_size + 2:.1f}" '
            f'font-weight="800" fill="#0F172A">{esc(ds.id)}</text>'
        )
        body_cx = x_div + (ds.w - ds.id_w) / 2.0
        line_h = ds.font_size * 1.24
        total_h = (len(ds.lines) - 1) * line_h
        start_y = ds.cy - total_h / 2.0 + ds.font_size * 0.35
        for idx, ln in enumerate(ds.lines):
            parts.append(
                f'<text x="{body_cx:.1f}" y="{start_y + idx * line_h:.1f}" '
                f'text-anchor="middle" font-family="{FONT_FAMILY}" font-size="{ds.font_size:.1f}" '
                f'font-weight="700" fill="#0F172A">{esc(ln)}</text>'
            )
    parts.append("</g>")

    # Layer 5: Extra Collector Bus Taps & Flow Arrows (drawn ON TOP of node borders so arrowheads are never clipped)
    if extra_svg_under_flows:
        parts.append('<g id="bus-taps">')
        parts.extend(extra_svg_under_flows)
        parts.append("</g>")

    trimmed_pts_list = [
        trim_flow_endpoints_from_borders(flow.pts, node_boxes, trim_dist=1.8)
        for flow in flows
    ]

    vertical_segs: list[tuple[int, float, float, float]] = []
    for f_idx, pts in enumerate(trimmed_pts_list):
        if flows[f_idx].no_hops:
            continue
        for i in range(len(pts) - 1):
            x1, y1 = pts[i]
            x2, y2 = pts[i + 1]
            if abs(x1 - x2) < 1e-6 and abs(y1 - y2) > 1e-6:
                vertical_segs.append((f_idx, x1, min(y1, y2), max(y1, y2)))

    parts.append('<g id="data-flows">')
    for f_idx, flow in enumerate(flows):
        d = build_smooth_orthogonal_path(
            f_idx,
            trimmed_pts_list[f_idx],
            vertical_segs,
            corner_r=16.0,
            hop_r=8.0,
            enable_hops=not flow.no_hops,
        )
        mid = color_ids[flow.color]
        start_attr = f' marker-start="url(#{mid}_start)"' if flow.bidir else ""
        dash_attr = ' stroke-dasharray="9 6"' if flow.dashed else ""
        parts.append(
            f'<path d="{d}" fill="none" stroke="{flow.color}" stroke-width="{flow.stroke_width:.1f}" '
            f'stroke-linejoin="round" stroke-linecap="round"{dash_attr}{start_attr} '
            f'marker-end="url(#{mid}_end)"/>'
        )
    parts.append("</g>")

    # Layer 6: White Pill Arrow Labels
    parts.append('<g id="flow-labels">')
    for flow in flows:
        if not flow.lines:
            continue
        lb = flow.label_box()
        parts.append(
            f'<rect x="{lb.x:.1f}" y="{lb.y:.1f}" width="{lb.w:.1f}" height="{lb.h:.1f}" '
            f'rx="11" fill="#FFFFFF" fill-opacity="0.96" stroke="{flow.pill_border}" stroke-width="1.5"/>'
        )
        line_h = flow.font_size * 1.24
        total_h = (len(flow.lines) - 1) * line_h
        lx, ly = flow.label_pos
        start_y = ly - total_h / 2.0 + flow.font_size * 0.34
        for idx, ln in enumerate(flow.lines):
            parts.append(
                f'<text x="{lx:.1f}" y="{start_y + idx * line_h:.1f}" '
                f'text-anchor="middle" font-family="{FONT_FAMILY}" font-size="{flow.font_size:.1f}" '
                f'font-weight="600" fill="#0F172A">{esc(ln)}</text>'
            )
    parts.append("</g>")

    # Layer 7: Compact Symbol Legend
    parts.append(
        build_legend_svg(
            include_datastore=(len(stores) > 0),
            include_bidir=include_bidir_legend,
            include_module=include_module_legend,
        )
    )

    parts.append("</svg>")
    return "\n".join(parts)


def build_legend_svg(
    include_datastore: bool,
    include_bidir: bool,
    include_module: bool,
) -> str:
    """Build a crisp, centered symbol legend bar at the bottom."""
    items: list[tuple[str, float]] = [
        ("entity", 300.0),
        ("process", 340.0),
    ]
    if include_datastore:
        items.append(("datastore", 440.0))
    items.append(("flow", 235.0))
    if include_bidir:
        items.append(("bidir", 340.0))
    if include_module:
        items.append(("module", 315.0))

    total_w = sum(w for _, w in items) + 60.0
    lx0 = (VIEW_W - total_w) / 2.0
    ly0 = 2334.0
    lh = 76.0

    out: list[str] = [
        f'<g id="legend" transform="translate({lx0:.1f}, {ly0:.1f})">',
        f'<rect x="0" y="0" width="{total_w:.1f}" height="{lh:.1f}" rx="12" '
        'fill="#F8FAFC" stroke="#CBD5E1" stroke-width="2.0"/>',
    ]

    cur_x = 34.0
    for kind, slot_w in items:
        if kind == "entity":
            out.append(
                f'<rect x="{cur_x:.1f}" y="19" width="60" height="38" rx="3" '
                'fill="#F1F5F9" stroke="#0F172A" stroke-width="2.4"/>'
            )
            out.append(
                f'<text x="{cur_x + 76:.1f}" y="45" font-family="{FONT_FAMILY}" '
                'font-size="22" font-weight="600" fill="#1E293B">External Entity</text>'
            )
        elif kind == "process":
            out.append(
                f'<rect x="{cur_x:.1f}" y="14" width="78" height="48" rx="11" '
                'fill="#FFFFFF" stroke="#0F172A" stroke-width="2.4"/>'
            )
            out.append(
                f'<line x1="{cur_x:.1f}" y1="31" x2="{cur_x + 78:.1f}" y2="31" '
                'stroke="#0F172A" stroke-width="2.0"/>'
            )
            out.append(
                f'<text x="{cur_x + 39:.1f}" y="26.5" text-anchor="middle" '
                f'font-family="{FONT_FAMILY}" font-size="13.5" font-weight="700" fill="#1E3A8A">1.0</text>'
            )
            out.append(
                f'<text x="{cur_x + 39:.1f}" y="51" text-anchor="middle" '
                f'font-family="{FONT_FAMILY}" font-size="13.5" font-weight="700" fill="#0F172A">Name</text>'
            )
            out.append(
                f'<text x="{cur_x + 94:.1f}" y="45" font-family="{FONT_FAMILY}" '
                'font-size="22" font-weight="600" fill="#1E293B">Process (ID / Name)</text>'
            )
        elif kind == "datastore":
            out.append(
                f'<rect x="{cur_x:.1f}" y="19" width="28" height="38" fill="#FEF3C7"/>'
            )
            out.append(
                f'<rect x="{cur_x + 28:.1f}" y="19" width="60" height="38" fill="#FFFBEB"/>'
            )
            out.append(
                f'<path d="M {cur_x + 88:.1f} 19 L {cur_x:.1f} 19 L {cur_x:.1f} 57 L {cur_x + 88:.1f} 57" '
                'fill="none" stroke="#0F172A" stroke-width="2.4" stroke-linecap="square"/>'
            )
            out.append(
                f'<line x1="{cur_x + 28:.1f}" y1="19" x2="{cur_x + 28:.1f}" y2="57" '
                'stroke="#0F172A" stroke-width="2.0"/>'
            )
            out.append(
                f'<text x="{cur_x + 14:.1f}" y="44" text-anchor="middle" '
                f'font-family="{FONT_FAMILY}" font-size="14" font-weight="800" fill="#0F172A">D#</text>'
            )
            out.append(
                f'<text x="{cur_x + 104:.1f}" y="45" font-family="{FONT_FAMILY}" '
                'font-size="22" font-weight="600" fill="#1E293B">Data Store (MySQL / Mongo)</text>'
            )
        elif kind == "flow":
            out.append(
                f'<line x1="{cur_x:.1f}" y1="38" x2="{cur_x + 70:.1f}" y2="38" '
                'stroke="#1E293B" stroke-width="2.8" marker-end="url(#arr_legend_end)"/>'
            )
            out.append(
                f'<text x="{cur_x + 86:.1f}" y="45" font-family="{FONT_FAMILY}" '
                'font-size="22" font-weight="600" fill="#1E293B">Data Flow</text>'
            )
        elif kind == "bidir":
            out.append(
                f'<line x1="{cur_x + 4:.1f}" y1="38" x2="{cur_x + 76:.1f}" y2="38" '
                'stroke="#1E293B" stroke-width="2.8" marker-start="url(#arr_legend_start)" '
                'marker-end="url(#arr_legend_end)"/>'
            )
            out.append(
                f'<text x="{cur_x + 92:.1f}" y="45" font-family="{FONT_FAMILY}" '
                'font-size="22" font-weight="600" fill="#1E293B">Query / Update Flow</text>'
            )
        elif kind == "module":
            out.append(
                f'<rect x="{cur_x:.1f}" y="19" width="66" height="38" rx="8" '
                'fill="#F8FAFC" stroke="#64748B" stroke-width="2.4" stroke-dasharray="8 5"/>'
            )
            out.append(
                f'<text x="{cur_x + 82:.1f}" y="45" font-family="{FONT_FAMILY}" '
                'font-size="22" font-weight="600" fill="#1E293B">Module Boundary</text>'
            )
        cur_x += slot_w

    out.append("</g>")
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Diagram 1: Level 0 DFD (Context Diagram)
# ---------------------------------------------------------------------------


def build_dfd_level0_svg() -> str:
    entities = [
        ExternalEntity("Customer", ["Customer"], cx=390, cy=860, w=350, h=190, font_size=36),
        ExternalEntity("Supplier", ["Supplier"], cx=3118, cy=860, w=350, h=190, font_size=36),
        ExternalEntity(
            "Staff",
            ["Store Manager / Staff"],
            cx=1754,
            cy=1970,
            w=530,
            h=155,
            font_size=36,
        ),
    ]

    processes = [
        ProcessNode(
            num="0.0",
            lines=[
                "Grocery Store Inventory",
                "Management & Analysis System",
            ],
            cx=1754,
            cy=860,
            w=760,
            h=315,
            header_h=72,
            num_font_size=36,
            name_font_size=36,
            tint="#DBEAFE",
        )
    ]

    flows = [
        DataFlow(
            pts=[(565, 800), (1374, 800)],
            lines=["Purchase Request & Payment Mode"],
            label_pos=(970, 800),
            color="#0F172A",
            font_size=27,
            stroke_width=3.2,
        ),
        DataFlow(
            pts=[(1374, 920), (565, 920)],
            lines=["Itemized FEFO Bill / Receipt"],
            label_pos=(970, 920),
            color="#0369A1",
            font_size=27,
            stroke_width=3.2,
        ),
        DataFlow(
            pts=[(2134, 800), (2943, 800)],
            lines=["Validated Purchase Order"],
            label_pos=(2538, 800),
            color="#0F172A",
            font_size=27,
            stroke_width=3.2,
        ),
        DataFlow(
            pts=[(2943, 920), (2134, 920)],
            lines=["Goods Delivery & Invoice"],
            label_pos=(2538, 920),
            color="#0F766E",
            font_size=27,
            stroke_width=3.2,
        ),
        DataFlow(
            pts=[
                (1600, 1892),
                (1600, 1765),
                (1250, 1765),
                (1250, 1140),
                (1550, 1140),
                (1550, 1018),
            ],
            lines=[
                "PO Requests, Quality Grade (A/B/C),",
                "Wastage Entry, Reorder Approvals",
            ],
            label_pos=(1250, 1455),
            color="#0F172A",
            font_size=27,
            stroke_width=3.2,
        ),
        DataFlow(
            pts=[
                (1958, 1018),
                (1958, 1140),
                (2258, 1140),
                (2258, 1765),
                (1908, 1765),
                (1908, 1892),
            ],
            lines=[
                "Stock & Expiry Alerts, Reorder Suggestions,",
                "Analytics & Audit Reports",
            ],
            label_pos=(2258, 1455),
            color="#4338CA",
            font_size=27,
            stroke_width=3.2,
        ),
    ]

    return render_dfd_svg(
        diagram_name="Level 0 DFD",
        title="Grocery Store Inventory Management and Analysis System — Level 0 DFD (Context Diagram)",
        subtitle="System Context Boundary  •  3 External Entities  •  6 Balanced Data Flows",
        entities=entities,
        processes=processes,
        stores=[],
        flows=flows,
        include_module_legend=False,
        include_bidir_legend=False,
    )


# ---------------------------------------------------------------------------
# Diagram 2: Level 1 DFD (System Overview)
# ---------------------------------------------------------------------------


def build_dfd_level1_svg() -> str:
    entities = [
        ExternalEntity("Supplier", ["Supplier"], cx=215, cy=540, w=230, h=140, font_size=28),
        ExternalEntity("Customer", ["Customer"], cx=215, cy=1830, w=230, h=140, font_size=28),
        ExternalEntity(
            "Staff",
            ["Store Manager", "/ Staff"],
            cx=3245,
            cy=1170,
            w=320,
            h=145,
            font_size=28,
        ),
    ]

    processes = [
        ProcessNode(
            num="1.0",
            lines=["Procurement &", "Goods Receiving"],
            cx=865,
            cy=540,
            w=420,
            h=160,
            header_h=46,
            num_font_size=25,
            name_font_size=24,
            tint="#DBEAFE",
        ),
        ProcessNode(
            num="2.0",
            lines=["FEFO Sales &", "Billing"],
            cx=865,
            cy=1830,
            w=420,
            h=160,
            header_h=46,
            num_font_size=25,
            name_font_size=24,
            tint="#DBEAFE",
        ),
        ProcessNode(
            num="4.0",
            lines=["AI Forecasting,", "Replenishment & Analytics"],
            cx=2540,
            cy=540,
            w=440,
            h=160,
            header_h=46,
            num_font_size=25,
            name_font_size=23,
            tint="#DBEAFE",
        ),
        ProcessNode(
            num="3.0",
            lines=["Expiry & Wastage", "Management"],
            cx=2540,
            cy=1830,
            w=430,
            h=160,
            header_h=46,
            num_font_size=25,
            name_font_size=24,
            tint="#DBEAFE",
        ),
    ]

    stores = [
        DataStore(
            id="D2",
            lines=["PurchaseOrder &", "POItem (MySQL)"],
            cx=435,
            cy=1170,
            w=420,
            h=102,
            id_w=62,
            font_size=22,
        ),
        DataStore(
            id="D1",
            lines=["Product & Supplier", "(MySQL)"],
            cx=1700,
            cy=570,
            w=430,
            h=102,
            id_w=62,
            font_size=22,
        ),
        DataStore(
            id="D3",
            lines=["StockBatch", "(MySQL)"],
            cx=1700,
            cy=970,
            w=430,
            h=102,
            id_w=62,
            font_size=22,
        ),
        DataStore(
            id="D4",
            lines=["Sale & SaleItem", "(MySQL)"],
            cx=1700,
            cy=1370,
            w=430,
            h=102,
            id_w=62,
            font_size=22,
        ),
        DataStore(
            id="D6",
            lines=["Market Prices, Runs &", "Audit Log (MongoDB)"],
            cx=1700,
            cy=1780,
            w=430,
            h=102,
            id_w=62,
            font_size=21,
            id_tint="#DCFCE7",
            body_tint="#F0FDF4",
        ),
        DataStore(
            id="D5",
            lines=["Wastage, Forecast &", "Reorder (MySQL)"],
            cx=2540,
            cy=1170,
            w=440,
            h=102,
            id_w=62,
            font_size=22,
        ),
    ]

    c_tx = "#0F172A"
    c_proc = "#1D4ED8"
    c_store = "#0F766E"
    c_ai = "#4338CA"
    c_warn = "#B45309"

    flows = [
        # --- Process 1.0 & External / Process-to-Process ---
        DataFlow(
            pts=[(3315, 1097), (3315, 240), (835, 240), (835, 460)],
            lines=["Create PO / Quality Grade (A/B/C)"],
            label_pos=(2040, 240),
            color=c_tx,
            font_size=22,
            stroke_width=3.2,
        ),
        DataFlow(
            pts=[(2540, 460), (2540, 355), (965, 355), (965, 460)],
            lines=["Approved Reorder (Create PO)"],
            label_pos=(1752, 355),
            color=c_ai,
            font_size=22,
        ),
        DataFlow(
            pts=[(655, 502), (330, 502)],
            lines=["Validated", "Purchase Order"],
            label_pos=(492, 495),
            color=c_proc,
            font_size=20,
        ),
        DataFlow(
            pts=[(330, 582), (655, 582)],
            lines=["Goods Delivery", "& Invoice"],
            label_pos=(492, 592),
            color=c_tx,
            font_size=20,
        ),
        # --- Process 1.0 <-> Data Stores ---
        DataFlow(
            pts=[(1075, 550), (1485, 550)],
            lines=["Verify FSSAI", "Licence & MOQ"],
            label_pos=(1280, 550),
            bidir=True,
            color=c_proc,
            font_size=21,
        ),
        DataFlow(
            pts=[(720, 620), (720, 880), (435, 880), (435, 1119)],
            lines=["Save / Update PO"],
            label_pos=(575, 880),
            color=c_proc,
            font_size=21,
        ),
        DataFlow(
            pts=[(1075, 602), (1275, 602), (1275, 938), (1485, 938)],
            lines=["Create StockBatch", "(Auto Expiry)"],
            label_pos=(1275, 760),
            color=c_proc,
            font_size=21,
        ),
        DataFlow(
            pts=[(1015, 620), (1015, 1748), (1485, 1748)],
            lines=["Log PO / Receipt"],
            label_pos=(1015, 1480),
            color=c_store,
            font_size=21,
        ),
        # --- Process 2.0 <-> Customer & Data Stores ---
        DataFlow(
            pts=[(330, 1790), (655, 1790)],
            lines=["Order Items &", "Payment Mode"],
            label_pos=(492, 1785),
            color=c_tx,
            font_size=20,
        ),
        DataFlow(
            pts=[(655, 1872), (330, 1872)],
            lines=["Itemized FEFO", "Bill / Receipt"],
            label_pos=(492, 1882),
            color=c_proc,
            font_size=20,
        ),
        DataFlow(
            pts=[(855, 1750), (855, 1275), (1180, 1275), (1180, 995), (1485, 995)],
            lines=["FEFO Lock &", "Deduct Stock"],
            label_pos=(1180, 1130),
            bidir=True,
            color=c_proc,
            font_size=21,
        ),
        DataFlow(
            pts=[(1075, 1775), (1325, 1775), (1325, 1370), (1485, 1370)],
            lines=["Record Sale", "& SaleItem"],
            label_pos=(1325, 1560),
            color=c_proc,
            font_size=21,
        ),
        DataFlow(
            pts=[(1075, 1810), (1485, 1810)],
            lines=["Log Sale"],
            label_pos=(1280, 1810),
            color=c_store,
            font_size=21,
        ),
        # --- Process 3.0 <-> Staff & Data Stores ---
        DataFlow(
            pts=[(3085, 1205), (2960, 1205), (2960, 1790), (2755, 1790)],
            lines=["Spoilage Entry /", "Expiry Sweep"],
            label_pos=(2960, 1495),
            color=c_warn,
            font_size=21,
        ),
        DataFlow(
            pts=[(2755, 1865), (3245, 1865), (3245, 1242)],
            lines=["Near-Expiry Clearance Alerts"],
            label_pos=(3020, 1865),
            color=c_warn,
            font_size=21,
        ),
        DataFlow(
            pts=[(2385, 1750), (2385, 1555), (2005, 1555), (2005, 998), (1915, 998)],
            lines=["Scan & Zero", "Expired/Spoiled Stock"],
            label_pos=(2200, 1555),
            bidir=True,
            color=c_warn,
            font_size=20,
        ),
        DataFlow(
            pts=[(2540, 1750), (2540, 1221)],
            lines=["Write WastageLog &", "Read Forecasts"],
            label_pos=(2540, 1480),
            bidir=True,
            color=c_warn,
            font_size=20,
        ),
        DataFlow(
            pts=[(2325, 1798), (1915, 1798)],
            lines=["Log Wastage"],
            label_pos=(2120, 1798),
            color=c_store,
            font_size=21,
        ),
        # --- Process 4.0 <-> Data Stores & Staff ---
        DataFlow(
            pts=[(1915, 550), (2320, 550)],
            lines=["Product Shelf Life", "& Supplier Scores"],
            label_pos=(2118, 550),
            color=c_ai,
            font_size=20,
        ),
        DataFlow(
            pts=[(1915, 945), (2025, 945), (2025, 605), (2320, 605)],
            lines=["Usable Stock", "Levels"],
            label_pos=(2025, 765),
            color=c_ai,
            font_size=20,
        ),
        DataFlow(
            pts=[(1915, 1345), (2145, 1345), (2145, 685), (2355, 685), (2355, 620)],
            lines=["180-Day Sales", "History"],
            label_pos=(2145, 1020),
            color=c_ai,
            font_size=20,
        ),
        DataFlow(
            pts=[(1915, 1740), (2045, 1740), (2045, 1445), (2290, 1445), (2290, 1065), (2415, 1065), (2415, 620)],
            lines=["Wholesale", "Mandi Prices"],
            label_pos=(2235, 1445),
            color=c_store,
            font_size=20,
        ),
        DataFlow(
            pts=[(2540, 620), (2540, 1119)],
            lines=["Store Forecasts &", "Reorder Suggestions"],
            label_pos=(2540, 870),
            color=c_ai,
            font_size=21,
        ),
        DataFlow(
            pts=[
                (2690, 620),
                (2690, 1035),
                (2815, 1035),
                (2815, 1690),
                (2015, 1690),
                (2015, 1766),
                (1915, 1766),
            ],
            lines=["Log Forecast Metrics", "& Approvals"],
            label_pos=(2815, 1350),
            color=c_store,
            font_size=20,
        ),
        DataFlow(
            pts=[(2760, 495), (3110, 495), (3110, 1097)],
            lines=["Reorder List, Profit", "& Scorecard Reports"],
            label_pos=(3110, 775),
            color=c_ai,
            font_size=21,
        ),
        DataFlow(
            pts=[(3085, 1135), (2945, 1135), (2945, 580), (2760, 580)],
            lines=["Approve / Reject", "Reorder"],
            label_pos=(2945, 890),
            color=c_tx,
            font_size=21,
        ),
    ]

    return render_dfd_svg(
        diagram_name="Level 1 DFD",
        title="Grocery Store Inventory Management and Analysis System — Level 1 DFD",
        subtitle="4 Core Processes  •  6 Data Stores (MySQL + MongoDB)  •  Balanced Data Flows",
        entities=entities,
        processes=processes,
        stores=stores,
        flows=flows,
        include_module_legend=False,
        include_bidir_legend=True,
    )


# ---------------------------------------------------------------------------
# Diagram 3: Level 2 DFD (Detailed Sub-Process Decomposition)
# ---------------------------------------------------------------------------


def build_dfd_level2_svg() -> str:
    modules = [
        ModuleZone(
            title="Module 1: Procurement & Receiving (1.0)",
            x=465,
            y=355,
            w=685,
            h=640,
            accent="#1D4ED8",
            fill="#F8FAFC",
        ),
        ModuleZone(
            title="Module 2: FEFO Sales & Billing (2.0)",
            x=465,
            y=1330,
            w=685,
            h=820,
            accent="#0369A1",
            fill="#F8FAFC",
        ),
        ModuleZone(
            title="Module 4: AI Forecasting, Replenishment & Analytics (4.0)",
            x=2145,
            y=355,
            w=985,
            h=775,
            accent="#4338CA",
            fill="#F8FAFC",
        ),
        ModuleZone(
            title="Module 3: Expiry & Wastage (3.0)",
            x=2180,
            y=1455,
            w=950,
            h=695,
            accent="#B45309",
            fill="#F8FAFC",
        ),
    ]

    entities = [
        ExternalEntity("Supplier", ["Supplier"], cx=175, cy=655, w=200, h=125, font_size=26),
        ExternalEntity("Customer", ["Customer"], cx=175, cy=1740, w=200, h=125, font_size=26),
        ExternalEntity(
            "Staff",
            ["Store Manager", "/ Staff"],
            cx=3305,
            cy=1170,
            w=260,
            h=145,
            font_size=25,
        ),
    ]

    processes = [
        # Module 1 (cx=830, x=605..1055)
        ProcessNode(
            num="1.1",
            lines=["Validate FSSAI Licence", "& Create PO"],
            cx=830,
            cy=495,
            w=450,
            h=142,
            header_h=40,
            num_font_size=22,
            name_font_size=21,
            tint="#DBEAFE",
        ),
        ProcessNode(
            num="1.2",
            lines=["Receive Goods, Grade (A/B/C)", "& Auto-Expiry"],
            cx=830,
            cy=845,
            w=450,
            h=146,
            header_h=40,
            num_font_size=22,
            name_font_size=20,
            tint="#DBEAFE",
        ),
        # Module 2 (cx=830, x=620..1040)
        ProcessNode(
            num="2.1",
            lines=["FEFO Batch Allocation", "(Row Lock)"],
            cx=830,
            cy=1520,
            w=420,
            h=142,
            header_h=40,
            num_font_size=22,
            name_font_size=21,
            tint="#E0F2FE",
        ),
        ProcessNode(
            num="2.2",
            lines=["Atomic Checkout", "& Receipt"],
            cx=830,
            cy=1975,
            w=420,
            h=142,
            header_h=40,
            num_font_size=22,
            name_font_size=21,
            tint="#E0F2FE",
        ),
        # Module 4: 4.1 ABOVE 4.2, with 4.3 to the right
        ProcessNode(
            num="4.1",
            lines=["ML Demand Forecasting", "(GBM)"],
            cx=2395,
            cy=575,
            w=360,
            h=142,
            header_h=40,
            num_font_size=22,
            name_font_size=20.5,
            tint="#E0E7FF",
        ),
        ProcessNode(
            num="4.2",
            lines=["ABC–XYZ Safety Stock &", "Reorder Generation"],
            cx=2395,
            cy=955,
            w=360,
            h=142,
            header_h=40,
            num_font_size=22,
            name_font_size=19.5,
            tint="#E0E7FF",
        ),
        ProcessNode(
            num="4.3",
            lines=["Reorder Approval &", "Analytics Reporting"],
            cx=2935,
            cy=635,
            w=360,
            h=146,
            header_h=40,
            num_font_size=22,
            name_font_size=20,
            tint="#E0E7FF",
        ),
        # Module 3 (3.1 cx=2515 x=2325..2705, 3.2 cx=2565 x=2355..2775)
        ProcessNode(
            num="3.1",
            lines=["Scheduled Nightly", "Expiry Sweep"],
            cx=2515,
            cy=1650,
            w=380,
            h=142,
            header_h=40,
            num_font_size=22,
            name_font_size=21,
            tint="#FEF3C7",
        ),
        ProcessNode(
            num="3.2",
            lines=["Manual Spoilage &", "Markdown Alerts"],
            cx=2565,
            cy=1975,
            w=420,
            h=142,
            header_h=40,
            num_font_size=22,
            name_font_size=21,
            tint="#FEF3C7",
        ),
    ]

    # Central spine: cx=1595, w=390 -> x=1400..1790
    stores = [
        DataStore(
            id="D1",
            lines=["Product & Supplier", "(MySQL)"],
            cx=1595,
            cy=490,
            w=390,
            h=92,
            id_w=56,
            font_size=19,
        ),
        DataStore(
            id="D2",
            lines=["PurchaseOrder &", "POItem (MySQL)"],
            cx=1595,
            cy=780,
            w=390,
            h=92,
            id_w=56,
            font_size=19,
        ),
        DataStore(
            id="D3",
            lines=["StockBatch", "(MySQL)"],
            cx=1595,
            cy=1075,
            w=390,
            h=92,
            id_w=56,
            font_size=19,
        ),
        DataStore(
            id="D4",
            lines=["Sale & SaleItem", "(MySQL)"],
            cx=1595,
            cy=1375,
            w=390,
            h=92,
            id_w=56,
            font_size=19,
        ),
        DataStore(
            id="D6",
            lines=["Market Prices, Runs &", "Audit Log (MongoDB)"],
            cx=1595,
            cy=1690,
            w=390,
            h=104,
            id_w=56,
            font_size=18.5,
            id_tint="#DCFCE7",
            body_tint="#F0FDF4",
        ),
        DataStore(
            id="D5",
            lines=["Wastage, Forecast &", "Reorder (MySQL)"],
            cx=2640,
            cy=1270,
            w=380,
            h=94,
            id_w=56,
            font_size=19,
        ),
    ]

    c_tx = "#0F172A"
    c_m1 = "#1D4ED8"
    c_m2 = "#0369A1"
    c_m3 = "#B45309"
    c_m4 = "#4338CA"
    c_log = "#0F766E"

    # Explicit vertical collector bus at x=1840 tapping ALL SIX stores (D1, D2, D3, D4, D5, D6)
    bus_x = 1840.0
    extra_bus = [
        # Taps from D1, D2, D3, D4, D6 right edge (1790) -> bus_x (1840)
        f'<path d="M 1790.0 470 L {bus_x:.1f} 470" fill="none" stroke="{c_m4}" stroke-width="2.6"/>',
        f'<path d="M 1790.0 780 L {bus_x:.1f} 780" fill="none" stroke="{c_m4}" stroke-width="2.6"/>',
        f'<path d="M 1790.0 1095 L {bus_x:.1f} 1095" fill="none" stroke="{c_m4}" stroke-width="2.6"/>',
        f'<path d="M 1790.0 1395 L {bus_x:.1f} 1395" fill="none" stroke="{c_m4}" stroke-width="2.6"/>',
        f'<path d="M 1790.0 1714 L {bus_x:.1f} 1714" fill="none" stroke="{c_m4}" stroke-width="2.6"/>',
        # Tap from D5 left edge (2450, 1252) -> bus_x (1840, 1252)
        f'<path d="M 2450.0 1252 L {bus_x:.1f} 1252" fill="none" stroke="{c_m4}" stroke-width="2.6"/>',
        # Junction dots at all 6 collector taps (D1-D6)
        f'<circle cx="{bus_x:.1f}" cy="470" r="6.0" fill="{c_m4}"/>',
        f'<circle cx="{bus_x:.1f}" cy="780" r="6.0" fill="{c_m4}"/>',
        f'<circle cx="{bus_x:.1f}" cy="1095" r="6.0" fill="{c_m4}"/>',
        f'<circle cx="{bus_x:.1f}" cy="1252" r="6.0" fill="{c_m4}"/>',
        f'<circle cx="{bus_x:.1f}" cy="1395" r="6.0" fill="{c_m4}"/>',
        f'<circle cx="{bus_x:.1f}" cy="1714" r="6.0" fill="{c_m4}"/>',
    ]

    flows = [
        # --- Top Highways into Module 1 ---
        DataFlow(
            pts=[(3435, 1140), (3455, 1140), (3455, 195), (425, 195), (425, 815), (605, 815)],
            lines=["Quality Grade (A/B/C)"],
            label_pos=(1980, 195),
            color=c_tx,
            font_size=20,
        ),
        DataFlow(
            pts=[(3395, 1097), (3395, 250), (965, 250), (965, 424)],
            lines=["Create PO Request"],
            label_pos=(1980, 250),
            color=c_tx,
            font_size=20,
        ),
        DataFlow(
            pts=[(2935, 562), (2935, 305), (1025, 305), (1025, 424)],
            lines=["Approved Reorder (Create PO)"],
            label_pos=(1915, 305),
            color=c_m4,
            font_size=20,
        ),
        # --- Module 1 Flows ---
        DataFlow(
            pts=[(605, 495), (175, 495), (175, 592)],
            lines=["Validated PO"],
            label_pos=(330, 495),
            color=c_m1,
            font_size=19,
        ),
        DataFlow(
            pts=[(175, 718), (175, 875), (605, 875)],
            lines=["Goods Delivery", "& Invoice"],
            label_pos=(330, 875),
            color=c_tx,
            font_size=19,
        ),
        DataFlow(
            pts=[(1055, 485), (1400, 485)],
            lines=["Verify FSSAI", "Licence & MOQ"],
            label_pos=(1228, 485),
            bidir=True,
            color=c_m1,
            font_size=19,
        ),
        DataFlow(
            pts=[(1055, 535), (1245, 535), (1245, 760), (1400, 760)],
            lines=["Save PO & POItem"],
            label_pos=(1245, 645),
            color=c_m1,
            font_size=19,
        ),
        DataFlow(
            pts=[(1055, 815), (1400, 815)],
            lines=["Update PO Status"],
            label_pos=(1235, 815),
            color=c_m1,
            font_size=19,
        ),
        DataFlow(
            pts=[(1055, 875), (1245, 875), (1245, 1052), (1400, 1052)],
            lines=["Create StockBatch", "(Auto Expiry)"],
            label_pos=(1245, 965),
            color=c_m1,
            font_size=19,
        ),
        DataFlow(
            pts=[(930, 918), (930, 1215), (1105, 1215), (1105, 1660), (1400, 1660)],
            lines=["Log PO / Receipt"],
            label_pos=(1010, 1215),
            color=c_log,
            font_size=19,
        ),
        # --- Module 2 Flows ---
        DataFlow(
            pts=[(175, 1677), (175, 1520), (620, 1520)],
            lines=["Order Items &", "Payment Mode"],
            label_pos=(380, 1520),
            color=c_tx,
            font_size=19,
        ),
        DataFlow(
            pts=[(830, 1591), (830, 1904)],
            lines=["Allocated Batches", "& Payment"],
            label_pos=(830, 1748),
            color=c_m2,
            font_size=19,
        ),
        DataFlow(
            pts=[(620, 1975), (175, 1975), (175, 1803)],
            lines=["Itemized FEFO", "Bill / Receipt"],
            label_pos=(380, 1975),
            color=c_m2,
            font_size=19,
        ),
        DataFlow(
            pts=[(1040, 1485), (1285, 1485), (1285, 1095), (1400, 1095)],
            lines=["FEFO Batch", "Row Lock"],
            label_pos=(1285, 1255),
            bidir=True,
            color=c_m2,
            font_size=19,
        ),
        DataFlow(
            pts=[(945, 1904), (945, 1845), (1380, 1845), (1380, 1112), (1400, 1112)],
            lines=["Deduct Stock Qty"],
            label_pos=(1095, 1845),
            color=c_m2,
            font_size=18,
        ),
        DataFlow(
            pts=[(1040, 1945), (1205, 1945), (1205, 1375), (1400, 1375)],
            lines=["Record Sale", "& SaleItem"],
            label_pos=(1205, 1525),
            color=c_m2,
            font_size=19,
        ),
        DataFlow(
            pts=[(1040, 2005), (1285, 2005), (1285, 1714), (1400, 1714)],
            lines=["Log Sale"],
            label_pos=(1165, 2005),
            color=c_log,
            font_size=19,
        ),
        # --- Module 4 Flows (4.1 ABOVE 4.2 -> 4.3) ---
        DataFlow(
            pts=[(1840, 1714), (1840, 412), (2825, 412), (2825, 562)],
            lines=["Analytics & Audit Feeds (D1–D6)"],
            label_pos=(2395, 412),
            color=c_m4,
            font_size=19,
            stroke_width=3.2,
        ),
        DataFlow(
            pts=[(1790, 512), (1915, 512), (1915, 898), (2215, 898)],
            lines=["Product &", "Supplier", "Params"],
            label_pos=(1915, 720),
            color=c_m4,
            font_size=16.5,
        ),
        DataFlow(
            pts=[(1790, 1345), (1995, 1345), (1995, 555), (2215, 555)],
            lines=["180-Day", "Sales", "History"],
            label_pos=(1995, 1170),
            color=c_m4,
            font_size=16.5,
        ),
        DataFlow(
            pts=[(1995, 945), (2215, 945)],
            lines=["ABC–XYZ", "Sales"],
            label_pos=(2055, 945),
            color=c_m4,
            font_size=16.5,
            no_hops=True,
        ),
        DataFlow(
            pts=[(1790, 1648), (1880, 1648), (1880, 1475), (2130, 1475), (2130, 600), (2215, 600)],
            lines=["Wholesale", "Mandi", "Prices"],
            label_pos=(2130, 755),
            color=c_log,
            font_size=16,
        ),
        DataFlow(
            pts=[(1790, 1052), (2290, 1052), (2290, 1026)],
            lines=["Usable Stock"],
            label_pos=(2290, 1082),
            color=c_m4,
            font_size=17,
        ),
        DataFlow(
            pts=[(2575, 560), (2680, 560), (2680, 1223)],
            lines=["Write", "DemandForecast"],
            label_pos=(2672, 800),
            color=c_m4,
            font_size=17,
        ),
        DataFlow(
            pts=[
                (2260, 646),
                (2260, 685),
                (2195, 685),
                (2195, 1180),
                (2290, 1180),
                (2290, 1395),
                (1910, 1395),
                (1910, 1672),
                (1790, 1672),
            ],
            lines=["Log Run", "Metrics"],
            label_pos=(2290, 1325),
            color=c_log,
            font_size=17,
        ),
        DataFlow(
            pts=[(2470, 1223), (2470, 1026)],
            lines=["Read", "Forecasts"],
            label_pos=(2470, 1165),
            color=c_m4,
            font_size=17,
        ),
        DataFlow(
            pts=[(2575, 955), (2600, 955), (2600, 1223)],
            lines=["Write Reorder", "Suggestion"],
            label_pos=(2595, 1075),
            color=c_m4,
            font_size=17,
        ),
        DataFlow(
            pts=[(2805, 708), (2805, 1223)],
            lines=["Read Suggestions &", "Update Decision"],
            label_pos=(2805, 925),
            bidir=True,
            color=c_m4,
            font_size=17,
        ),
        DataFlow(
            pts=[(3005, 708), (3005, 1365), (1945, 1365), (1945, 1692), (1790, 1692)],
            lines=["Log Approval", "& Audit"],
            label_pos=(3005, 1160),
            color=c_log,
            font_size=18,
        ),
        DataFlow(
            pts=[(3115, 600), (3265, 600), (3265, 1097)],
            lines=["Profit, ABC–XYZ,", "Scorecard, Reorder", "& Audit Reports"],
            label_pos=(3265, 815),
            color=c_m4,
            font_size=18,
        ),
        DataFlow(
            pts=[(3175, 1145), (3135, 1145), (3135, 675), (3115, 675)],
            lines=["Approve / Reject", "Reorder"],
            label_pos=(3115, 995),
            color=c_tx,
            font_size=18,
        ),
        # --- Module 3 Flows ---
        DataFlow(
            pts=[(2325, 1650), (2072, 1650), (2072, 1075), (1790, 1075)],
            lines=["Scan Expired &", "Zero Qty"],
            label_pos=(2215, 1650),
            bidir=True,
            color=c_m3,
            font_size=17,
        ),
        DataFlow(
            pts=[(2625, 1579), (2625, 1317)],
            lines=["Write EXPIRED", "WastageLog"],
            label_pos=(2625, 1510),
            color=c_m3,
            font_size=18,
        ),
        DataFlow(
            pts=[(3175, 1205), (3025, 1205), (3025, 1945), (2775, 1945)],
            lines=["Spoilage Entry"],
            label_pos=(3025, 1825),
            color=c_m3,
            font_size=19,
        ),
        DataFlow(
            pts=[(2775, 2015), (3305, 2015), (3305, 1242)],
            lines=["Near-Expiry Markdown Alerts"],
            label_pos=(3045, 2015),
            color=c_m3,
            font_size=19,
        ),
        DataFlow(
            pts=[(2355, 1935), (2098, 1935), (2098, 1110), (1790, 1110)],
            lines=["Deduct Spoiled Qty"],
            label_pos=(2235, 1935),
            bidir=True,
            color=c_m3,
            font_size=18,
        ),
        DataFlow(
            pts=[(2355, 2005), (1875, 2005), (1875, 1734), (1790, 1734)],
            lines=["Log Wastage"],
            label_pos=(2120, 2005),
            color=c_log,
            font_size=19,
        ),
        DataFlow(
            pts=[(2715, 1904), (2715, 1775), (2835, 1775), (2835, 1317), (2715, 1317)],
            lines=["Write SPOILED Log", "& Read Forecasts"],
            label_pos=(2835, 1635),
            bidir=True,
            color=c_m3,
            font_size=18,
        ),
    ]

    return render_dfd_svg(
        diagram_name="Level 2 DFD",
        title="Grocery Store Inventory Management and Analysis System — Level 2 DFD (Detailed Decomposition)",
        subtitle="4 Module Zones  •  9 Sub-Processes  •  6 Hybrid Data Stores  •  Balanced Across Levels 0, 1 & 2",
        entities=entities,
        processes=processes,
        stores=stores,
        flows=flows,
        modules=modules,
        extra_svg_under_flows=extra_bus,
        include_module_legend=True,
        include_bidir_legend=True,
    )


# ---------------------------------------------------------------------------
# Entry Point
# ---------------------------------------------------------------------------


def main() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    docs_dir = repo_root / "docs"
    docs_dir.mkdir(parents=True, exist_ok=True)

    targets = [
        ("dfd_level0.png", build_dfd_level0_svg),
        ("dfd_level1.png", build_dfd_level1_svg),
        ("dfd_level2.png", build_dfd_level2_svg),
    ]

    for filename, builder in targets:
        out_path = docs_dir / filename
        svg = builder()
        render_svg_to_png(svg, out_path)
        w, h, dpi = read_png_info(out_path)
        print(
            f"Generated {out_path} ({w}x{h}, {dpi:.3f} DPI, {out_path.stat().st_size:,} bytes)"
        )


if __name__ == "__main__":
    main()
