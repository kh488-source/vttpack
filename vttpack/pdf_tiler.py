"""Pure-Python ISO 32000-1 (PDF 1.7) calibrated 1-inch-per-square tiled print PDF generator.

Zero external PDF library dependencies (stdlib + Pillow only).
Generates byte-deterministic PDFs with:
- Exact 72.0 pt = 1.000 inch physical scale (1 grid square = 72.0000 pt)
- US Letter (612.0 x 792.0 pt) and ISO 216 A4 (595.2756 x 841.8898 pt) presets
- Cropped tile rasters, corner crop ticks and margin-only overlap guides
- Compact footer with map name, tile coordinate (R{r}C{c}), and 100% print instruction
- Physical 1.00 in (72.0 pt) / 25.4 mm calibration check bar where margins allow
- Optional Page 1 Assembly Overview + dedicated 1"x1" square & 3"/50mm calibration test sheet
"""
from __future__ import annotations

import io
import math
from dataclasses import dataclass
from typing import Any

from PIL import Image

from . import __version__
from .budget import flatten_to_rgb
from .errors import ERR_INVALID_ARGS, ERR_PRINT_PAGE_LIMIT, EXIT_INPUT_ERROR, EXIT_QA_GATE_FAILED, VTTPackError

PT_PER_INCH = 72.0
MM_PER_INCH = 25.4
PAPER_WHITE = (255, 255, 255)  # v1.0.1: transparent map areas print as paper, not as a black ink flood
MAX_TILE_PAGES = 500  # v1.0.1: runaway tiling guard (e.g. a mis-read 1920x1080-square map = 29,415 pages)

PAPER_SIZES_PT: dict[str, tuple[float, float]] = {
    "letter": (612.0, 792.0),  # 8.5 x 11.0 in
    "a4": (round(210.0 / MM_PER_INCH * PT_PER_INCH, 4), round(297.0 / MM_PER_INCH * PT_PER_INCH, 4)),
}


@dataclass
class PrintTile:
    label: str
    row: int
    col: int
    src_box_pt: list[float]  # [x0, y0, x1, y1] in top-left map points
    content_w_pt: float
    content_h_pt: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "row": self.row,
            "col": self.col,
            "src_box_pt": self.src_box_pt,
            "content_w_pt": self.content_w_pt,
            "content_h_pt": self.content_h_pt,
        }


@dataclass
class PrintPlan:
    paper: str
    page_w_pt: float
    page_h_pt: float
    margin_pt: float
    overlap_pt: float
    usable_w_pt: float
    usable_h_pt: float
    step_w_pt: float
    step_h_pt: float
    map_w_pt: float
    map_h_pt: float
    cols: int
    rows: int
    tiles: list[PrintTile]

    def to_dict(self) -> dict[str, Any]:
        return {
            "standard": "ISO 32000-1 (PDF 1.7), 72.0 pt/inch, 1 grid square = 1.000 inch",
            "paper": self.paper,
            "page_size_pt": [self.page_w_pt, self.page_h_pt],
            "margin_pt": self.margin_pt,
            "overlap_pt": self.overlap_pt,
            "usable_tile_pt": [self.usable_w_pt, self.usable_h_pt],
            "advance_step_pt": [self.step_w_pt, self.step_h_pt],
            "map_physical_pt": [self.map_w_pt, self.map_h_pt],
            "cols": self.cols,
            "rows": self.rows,
            "tile_page_count": len(self.tiles),
            "tiles": [t.to_dict() for t in self.tiles],
        }


def compute_print_plan(
    map_size_x_sq: float,
    map_size_y_sq: float,
    paper: str,
    *,
    margin_in: float = 0.5,
    overlap_in: float = 0.25,
) -> PrintPlan:
    """Compute exact ISO 32000-1 1-inch-per-square print tiling geometry."""
    paper_key = paper.lower()
    if paper_key not in PAPER_SIZES_PT:
        raise VTTPackError(ERR_INVALID_ARGS, f"Unsupported paper preset: {paper!r}. Use 'letter' or 'a4'.", EXIT_INPUT_ERROR)
    if not (math.isfinite(margin_in) and math.isfinite(overlap_in) and math.isfinite(map_size_x_sq) and math.isfinite(map_size_y_sq)):
        raise VTTPackError(ERR_INVALID_ARGS, "Print margin, overlap and map size must be finite numbers.", EXIT_INPUT_ERROR)
    if not 0 <= margin_in <= 2 or not 0 <= overlap_in <= 1:
        raise VTTPackError(ERR_INVALID_ARGS, "Use a 0..2 inch margin and 0..1 inch overlap.")
    if not (0.00001 <= map_size_x_sq <= 12000 and 0.00001 <= map_size_y_sq <= 12000):
        raise VTTPackError(ERR_INVALID_ARGS, "Grid size outside supported bounds.")

    pw, ph = PAPER_SIZES_PT[paper_key]
    m = round(margin_in * PT_PER_INCH, 4)
    o = round(overlap_in * PT_PER_INCH, 4)
    uw = round(pw - 2.0 * m, 4)
    uh = round(ph - 2.0 * m, 4)
    if uw <= 36.0 or uh <= 36.0:
        raise VTTPackError(ERR_INVALID_ARGS, f"Margin {margin_in} in leaves insufficient printable area on {paper_key}.", EXIT_INPUT_ERROR)
    if o >= min(uw, uh):
        raise VTTPackError(ERR_INVALID_ARGS, f"Overlap ({overlap_in} in) must be smaller than usable tile size.", EXIT_INPUT_ERROR)

    sw = round(uw - o, 4)
    sh = round(uh - o, 4)
    mw = round(map_size_x_sq * PT_PER_INCH, 4)
    mh = round(map_size_y_sq * PT_PER_INCH, 4)

    cols = 1 if mw <= uw + 1e-6 else 1 + math.ceil((mw - uw - 1e-9) / sw)
    rows = 1 if mh <= uh + 1e-6 else 1 + math.ceil((mh - uh - 1e-9) / sh)
    if cols * rows > MAX_TILE_PAGES:
        raise VTTPackError(
            ERR_PRINT_PAGE_LIMIT,
            f"Print tiling would need {cols * rows:,} pages on {paper_key} ({map_size_x_sq:g}x{map_size_y_sq:g} squares at "
            f"1 in/square), above the {MAX_TILE_PAGES:,}-page safety limit. Check the grid size, or drop print targets.",
            EXIT_QA_GATE_FAILED,
            {"pages": cols * rows, "limit": MAX_TILE_PAGES, "paper": paper_key},
        )

    tiles: list[PrintTile] = []
    for r in range(rows):
        y0 = round(r * sh, 4)
        y1 = round(min(y0 + uh, mh), 4)
        for c in range(cols):
            x0 = round(c * sw, 4)
            x1 = round(min(x0 + uw, mw), 4)
            tiles.append(
                PrintTile(
                    label=f"R{r + 1}C{c + 1}",
                    row=r + 1,
                    col=c + 1,
                    src_box_pt=[x0, y0, x1, y1],
                    content_w_pt=round(x1 - x0, 4),
                    content_h_pt=round(y1 - y0, 4),
                )
            )

    return PrintPlan(
        paper=paper_key,
        page_w_pt=pw,
        page_h_pt=ph,
        margin_pt=m,
        overlap_pt=o,
        usable_w_pt=uw,
        usable_h_pt=uh,
        step_w_pt=sw,
        step_h_pt=sh,
        map_w_pt=mw,
        map_h_pt=mh,
        cols=cols,
        rows=rows,
        tiles=tiles,
    )


def _pdf_escape_text(text: str) -> str:
    """Escape text for a PDF literal string (ASCII-safe WinAnsi)."""
    ascii_text = text.encode("ascii", errors="replace").decode("ascii")
    return ascii_text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _encode_jpeg_for_pdf(img: Image.Image, quality: int = 90) -> tuple[bytes, int, int]:
    rgb = flatten_to_rgb(img, PAPER_WHITE)
    buf = io.BytesIO()
    rgb.save(buf, format="JPEG", quality=quality, optimize=True, subsampling=2)
    return buf.getvalue(), rgb.size[0], rgb.size[1]


class _DeterministicPDFWriter:
    """Minimal, self-contained ISO 32000-1 PDF 1.7 writer."""

    def __init__(self) -> None:
        self._objects: list[bytes] = []
        self._pages: list[int] = []
        # Reserve object IDs 1..5:
        # 1: Catalog, 2: Pages, 3: Helvetica, 4: Helvetica-Bold, 5: Info
        self._objects.extend([b"", b"", b"", b"", b""])

    def _add_obj(self, body: bytes) -> int:
        self._objects.append(body)
        return len(self._objects)

    def add_jpeg_xobject(self, jpeg_bytes: bytes, width_px: int, height_px: int) -> int:
        header = (
            f"<< /Type /XObject /Subtype /Image /Width {width_px} /Height {height_px} "
            f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length {len(jpeg_bytes)} >>\nstream\n"
        ).encode("ascii")
        return self._add_obj(header + jpeg_bytes + b"\nendstream")

    def add_page(self, width_pt: float, height_pt: float, content_stream: bytes, xobjects: dict[str, int]) -> int:
        stream_header = f"<< /Length {len(content_stream)} >>\nstream\n".encode("ascii")
        content_id = self._add_obj(stream_header + content_stream + b"\nendstream")
        xobj_str = " ".join(f"/{name} {oid} 0 R" for name, oid in sorted(xobjects.items()))
        page_dict = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width_pt:.4f} {height_pt:.4f}] "
            f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> /XObject << {xobj_str} >> >> "
            f"/Contents {content_id} 0 R >>"
        ).encode("ascii")
        page_id = self._add_obj(page_dict)
        self._pages.append(page_id)
        return page_id

    def serialize(self, title: str) -> bytes:
        kids = " ".join(f"{pid} 0 R" for pid in self._pages)
        self._objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
        self._objects[1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(self._pages)} >>".encode("ascii")
        self._objects[2] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
        self._objects[3] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>"
        self._objects[4] = (
            f"<< /Title ({_pdf_escape_text(title)}) /Producer (VTTPack {__version__}) "
            f"/Creator (VTTPack ISO 32000-1 Print Tiler) "
            f"/CreationDate (D:20260101000000Z) /ModDate (D:20260101000000Z) >>"
        ).encode("ascii")

        out = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
        offsets: list[int] = [0]
        for idx, body in enumerate(self._objects, start=1):
            offsets.append(len(out))
            out.extend(f"{idx} 0 obj\n".encode("ascii"))
            out.extend(body)
            out.extend(b"\nendobj\n")

        xref_offset = len(out)
        out.extend(f"xref\n0 {len(self._objects) + 1}\n".encode("ascii"))
        out.extend(b"0000000000 65535 f \n")
        for off in offsets[1:]:
            out.extend(f"{off:010d} 00000 n \n".encode("ascii"))

        out.extend(
            (
                f"trailer\n<< /Size {len(self._objects) + 1} /Root 1 0 R /Info 5 0 R >>\n"
                f"startxref\n{xref_offset}\n%%EOF\n"
            ).encode("ascii")
        )
        return bytes(out)


def _build_index_page_stream(plan: PrintPlan, map_title: str, map_size_x: float, map_size_y: float) -> bytes:
    """Reference sheet. Its margins are independent of the physical tile margins."""
    pw, ph = plan.page_w_pt, plan.page_h_pt
    m = 36.0
    ink, accent = "0.07 0.18 0.21", "0.66 0.19 0.10"
    cmds: list[str] = []

    def label(x: float, y: float, text: str, size: float = 9, bold: bool = False, color: str = ink) -> None:
        face = "F2" if bold else "F1"
        cmds.append(f"{color} rg BT /{face} {size:g} Tf {x:.4f} {y:.4f} Td ({_pdf_escape_text(text)}) Tj ET")

    label(m, ph - 44, "ASSEMBLY GUIDE   /   PRINT THIS PAGE FIRST", 9, True, accent)
    title = map_title if len(map_title) <= 30 else map_title[:27] + "..."
    label(m, ph - 72, title, 20 if len(title) < 25 else 16, True)
    label(m, ph - 91, f"{map_size_x:.4g} x {map_size_y:.4g} in assembled    /    {plan.paper.upper()}    /    "
          f"Tile layout: {plan.cols} x {plan.rows}    /    "
          f"{plan.margin_pt / 72:.3g} in margins", 10)
    cmds.append(f"{ink} RG 0.8 w {m} {ph - 103} m {pw - m} {ph - 103} l S")

    box_y = 252.0
    box_w, box_h = pw - 2 * m, ph - 121 - box_y
    scale = min(box_w / plan.map_w_pt, box_h / plan.map_h_pt)
    draw_w, draw_h = plan.map_w_pt * scale, plan.map_h_pt * scale
    ox, oy = m + (box_w - draw_w) / 2, box_y + (box_h - draw_h) / 2
    cmds.append(f"q {draw_w:.4f} 0 0 {draw_h:.4f} {ox:.4f} {oy:.4f} cm /Im0 Do Q")

    omitted = []
    for tile in plan.tiles:
        x0, y0, x1, y1 = tile.src_box_pt
        rx, ry = ox + x0 * scale, oy + (plan.map_h_pt - y1) * scale
        rw, rh = (x1 - x0) * scale, (y1 - y0) * scale
        cmds.append(f"{accent} RG 1 w {rx:.4f} {ry:.4f} {rw:.4f} {rh:.4f} re S")
        width = 14 + 6 * len(tile.label)
        if min(rw, plan.step_w_pt * scale) >= width and min(rh, plan.step_h_pt * scale) >= 23:
            left, bottom = rx + (rw - width) / 2, ry + rh / 2 - 9
            cmds.append(f"1 1 1 rg {left:.4f} {bottom:.4f} {width} 18 re B")
            label(left + 7, bottom + 5.5, tile.label, 10, True, accent)
        else:
            omitted.append(tile.label)

    if omitted:
        note = ", ".join(omitted) if len(omitted) <= 5 else f"{len(omitted)} tiles"
        label(m, 237, f"Too narrow to label here: {note}. All tiles follow in row order.", 8, True, accent)

    label(m, 225, "01    Print at Actual Size (100%).", 11, True)
    label(m, 209, "Turn off Fit, Shrink and any automatic scaling.")
    label(m, 195, "Check the square and both rulers before printing tiles.")
    x2 = m + 271
    label(x2, 225, "02    Assemble by row, left to right.", 11, True)
    if plan.overlap_pt and len(plan.tiles) > 1:
        label(x2, 209, f"Match the repeated {plan.overlap_pt / 72:.4g} in strip between tiles.")
        label(x2, 195, "Trim outside the map. Tape the aligned sheets.")
    else:
        label(x2, 209, "Trim outside the map using the printed border.")
        label(x2, 195, "Each grid square should measure one inch.")
    cmds.append(f"{ink} RG 0.8 w {m} 174 m {pw - m} 174 l S")
    label(m, 153, "CALIBRATION   /   MEASURE BETWEEN LINE CENTERS", 9, True, accent)

    sx, sy = m + 1, 56
    cmds.append(f"0 0 0 RG 1 w {sx} {sy} 72 72 re S")
    label(sx + 17, sy + 39, "1 x 1 in", 11, True)
    label(sx + 7, sy + 24, "25.4 x 25.4 mm", 8.5)
    rx = m + 137
    for y, count, step in ((103, 6, 36), (57, 5, 10 * PT_PER_INCH / MM_PER_INCH)):
        cmds.append(f"0 0 0 RG 1 w {rx} {y} m {rx + count * step:.4f} {y} l S")
        for i in range(count + 1):
            tx = rx + i * step
            major = count != 6 or i % 2 == 0
            top = y + (10 if major else 5)
            cmds.append(f"{tx:.4f} {y} m {tx:.4f} {top} l S")
            if major:
                label(tx - 3, y + 15, str(i // 2 if count == 6 else i * 10), 8.5)
    label(rx + 236, 106, "INCHES", 8, True)
    label(rx + 158, 60, "MILLIMETERS", 8, True)
    return "\n".join(cmds).encode("ascii")


def _build_tile_page_stream(plan: PrintPlan, tile: PrintTile, map_title: str) -> bytes:
    """Build PDF content stream for a single calibrated 1-inch-scale tile page."""
    pw, ph, m, o = plan.page_w_pt, plan.page_h_pt, plan.margin_pt, plan.overlap_pt
    cw, ch = tile.content_w_pt, tile.content_h_pt

    # Anchor tile to top-left of printable region so partial edge tiles align naturally
    x_draw = m
    y_draw = ph - m - ch

    cmds: list[str] = []

    # 1. Draw cropped map tile at exact physical 72 pt/in dimensions
    cmds.append(f"q {cw:.4f} 0 0 {ch:.4f} {x_draw:.4f} {y_draw:.4f} cm /Im1 Do Q")

    # 2. Outer cut border (thin dark hairline)
    cmds.append("q 0.2 0.2 0.2 RG 0.5 w")
    cmds.append(f"{x_draw:.4f} {y_draw:.4f} {cw:.4f} {ch:.4f} re S")
    cmds.append("Q")

    if m < 14:
        return "\n".join(cmds).encode("ascii")

    # 3. Exterior corner crop marks (10 pt ticks offset 3 pt outside tile frame)
    tick = 10.0
    gap = 3.0
    xL, xR = x_draw, x_draw + cw
    yB, yT = y_draw, y_draw + ch
    cmds.append("q 0 0 0 RG 0.6 w")
    # Bottom-left
    cmds.append(f"{xL - gap - tick:.4f} {yB:.4f} m {xL - gap:.4f} {yB:.4f} l S")
    cmds.append(f"{xL:.4f} {yB - gap - tick:.4f} m {xL:.4f} {yB - gap:.4f} l S")
    # Bottom-right
    cmds.append(f"{xR + gap:.4f} {yB:.4f} m {xR + gap + tick:.4f} {yB:.4f} l S")
    cmds.append(f"{xR:.4f} {yB - gap - tick:.4f} m {xR:.4f} {yB - gap:.4f} l S")
    # Top-left
    cmds.append(f"{xL - gap - tick:.4f} {yT:.4f} m {xL - gap:.4f} {yT:.4f} l S")
    cmds.append(f"{xL:.4f} {yT + gap:.4f} m {xL:.4f} {yT + gap + tick:.4f} l S")
    # Top-right
    cmds.append(f"{xR + gap:.4f} {yT:.4f} m {xR + gap + tick:.4f} {yT:.4f} l S")
    cmds.append(f"{xR:.4f} {yT + gap:.4f} m {xR:.4f} {yT + gap + tick:.4f} l S")
    cmds.append("Q")

    # 4. Keep overlap markers off the artwork.
    if o > 0.0:
        cmds.append("q 0.66 0.19 0.10 RG 1 w")
        for x, show in ((xL + o, tile.col > 1), (xR - o, tile.col < plan.cols)):
            if show and o < cw:
                for y, dy in ((yT, 1), (yB, -1)):
                    cmds.append(f"{x:.4f} {y + 2*dy:.4f} m {x:.4f} {y + 9*dy:.4f} l S")
        for y, show in ((yT - o, tile.row > 1), (yB + o, tile.row < plan.rows)):
            if show and o < ch:
                for x, dx in ((xL, -1), (xR, 1)):
                    cmds.append(f"{x + 2*dx:.4f} {y:.4f} m {x + 9*dx:.4f} {y:.4f} l S")
        cmds.append("Q")

    # 5. Top-margin 1.00-inch (72.0000 pt) physical calibration bar (when margin >= 24 pt)
    if m >= 24.0:
        bar_y = ph - m / 2.0 - 2.0
        bar_x1 = pw - 45
        bar_x0 = bar_x1 - 72.0
        cmds.append("q 0 0 0 RG 0.8 w")
        cmds.append(f"{bar_x0:.4f} {bar_y:.4f} m {bar_x1:.4f} {bar_y:.4f} l S")
        cmds.append(f"{bar_x0:.4f} {bar_y - 3.0:.4f} m {bar_x0:.4f} {bar_y + 4.0:.4f} l S")
        cmds.append(f"{bar_x0 + 36.0:.4f} {bar_y - 2.0:.4f} m {bar_x0 + 36.0:.4f} {bar_y + 3.0:.4f} l S")
        cmds.append(f"{bar_x1:.4f} {bar_y - 3.0:.4f} m {bar_x1:.4f} {bar_y + 4.0:.4f} l S")
        cmds.append("0 0 0 rg")
        cmds.append(f"BT /F1 7 Tf {bar_x0 - 88.0:.4f} {bar_y - 2.0:.4f} Td (1.00 in / 25.4 mm check:) Tj ET")
        cmds.append("Q")

    # 6. Never overprint the artwork, including when margin is zero.
    if m >= 24:
        y = m / 2 - 3
        short = map_title if len(map_title) <= 25 else map_title[:22] + "..."
        cmds.append("q 0.07 0.18 0.21 rg")
        cmds.append(f"BT /F2 9 Tf 47 {y:.4f} Td ({_pdf_escape_text(tile.label)}) Tj ET")
        cmds.append(f"BT /F1 9 Tf 108 {y:.4f} Td ({_pdf_escape_text(short)}) Tj ET")
        cmds.append(f"BT /F1 8 Tf {pw - 230:.4f} {y:.4f} Td (1 square = 1 inch    /    Print at Actual Size) Tj ET")
        cmds.append("Q")

    return "\n".join(cmds).encode("ascii")


def generate_tiled_print_pdf(
    img: Image.Image,
    *,
    map_title: str,
    map_size_x_sq: float,
    map_size_y_sq: float,
    paper: str = "letter",
    margin_in: float = 0.5,
    overlap_in: float = 0.25,
    include_index: bool = False,
    jpeg_quality: int = 90,
) -> tuple[bytes, PrintPlan, int]:
    """Generate a calibrated ISO 32000-1 tiled print PDF.

    Returns (pdf_bytes, print_plan, total_page_count).
    """
    plan = compute_print_plan(map_size_x_sq, map_size_y_sq, paper, margin_in=margin_in, overlap_in=overlap_in)
    rgb = flatten_to_rgb(img, PAPER_WHITE)
    img_w, img_h = rgb.size
    writer = _DeterministicPDFWriter()

    if include_index:
        # Downscale overview cleanly to max 1400 px on long edge to keep PDF compact
        max_overview = 1400
        scale_ov = min(1.0, max_overview / max(img_w, img_h))
        if scale_ov < 1.0:
            ov_img = rgb.resize((max(1, int(round(img_w * scale_ov))), max(1, int(round(img_h * scale_ov)))), Image.Resampling.LANCZOS)
        else:
            ov_img = rgb
        ov_jpeg, ov_w, ov_h = _encode_jpeg_for_pdf(ov_img, quality=85)
        ov_id = writer.add_jpeg_xobject(ov_jpeg, ov_w, ov_h)
        idx_stream = _build_index_page_stream(plan, map_title, map_size_x_sq, map_size_y_sq)
        writer.add_page(plan.page_w_pt, plan.page_h_pt, idx_stream, {"Im0": ov_id})

    # Render each tile with exact pixel crop corresponding to src_box_pt / map_physical_pt
    px_per_pt_x = img_w / plan.map_w_pt
    px_per_pt_y = img_h / plan.map_h_pt

    for tile in plan.tiles:
        x0_pt, y0_pt, x1_pt, y1_pt = tile.src_box_pt
        px0 = max(0, min(img_w - 1, int(round(x0_pt * px_per_pt_x))))
        py0 = max(0, min(img_h - 1, int(round(y0_pt * px_per_pt_y))))
        px1 = max(px0 + 1, min(img_w, int(round(x1_pt * px_per_pt_x))))
        py1 = max(py0 + 1, min(img_h, int(round(y1_pt * px_per_pt_y))))

        crop = rgb.crop((px0, py0, px1, py1))
        tile_jpeg, tw, th = _encode_jpeg_for_pdf(crop, quality=jpeg_quality)
        xobj_id = writer.add_jpeg_xobject(tile_jpeg, tw, th)
        stream = _build_tile_page_stream(plan, tile, map_title)
        writer.add_page(plan.page_w_pt, plan.page_h_pt, stream, {"Im1": xobj_id})

    pdf_bytes = writer.serialize(title=f"{map_title} ({plan.paper.upper()} 1-inch Print Tiles)")
    total_pages = len(plan.tiles) + (1 if include_index else 0)
    return pdf_bytes, plan, total_pages
