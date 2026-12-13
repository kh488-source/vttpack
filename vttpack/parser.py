"""Universal VTT (.dd2vtt/.uvtt/.df2vtt) and multi-variant raster parser & QA auditor."""
from __future__ import annotations

import base64
import binascii
import io
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image, UnidentifiedImageError

from .errors import (
    ERR_GRID_DIMENSION_MISMATCH,
    ERR_IMAGE_TOO_LARGE,
    ERR_INVALID_IMAGE_PAYLOAD,
    ERR_INVALID_NUMERIC,
    ERR_INVALID_RESOLUTION,
    ERR_SCHEMA_MISSING_FIELD,
    EXIT_INPUT_ERROR,
    EXIT_QA_GATE_FAILED,
    WARN_BAKED_LIGHTING_WITH_LIGHTS,
    WARN_DEGENERATE_WALL_PRUNED,
    WARN_GRID_ASSUMED,
    WARN_GRID_DIMENSION_MISMATCH,
    WARN_MALFORMED_PORTAL_SKIPPED,
    WARN_ROLL20_MARKETPLACE_LOW_PPI,
    WARN_ROLL20_MARKETPLACE_NOT_DIVISIBLE_70,
    WARN_ROLL20_MARKETPLACE_OVERSIZED_GRID,
    WARN_STEM_SANITIZED,
    WARN_LARGE_UVTT,
    WARN_WALL_OUT_OF_BOUNDS,
    WARN_WEBGL_TEXTURE_OVER_4096,
    WARN_WEBGL_TEXTURE_OVER_8192,
    WARN_WEBGL_TEXTURE_OVER_16384,
    VTTPackError,
    WarningEntry,
)
from .jsonio import read_json
from .limits import InputBudget, MAX_EDGE, MAX_MAP_BYTES, MAX_MAP_PIXELS
from .security import read_input, sanitize_output_stem

UVTT_EXTENSIONS = frozenset({".dd2vtt", ".uvtt", ".df2vtt"})
RASTER_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp"})

MAX_IMAGE_PIXELS = MAX_MAP_PIXELS
DEFAULT_MAX_INPUT_BYTES = MAX_MAP_BYTES
LARGE_UVTT_BYTES = 20_000_000  # local file-size advisory
MIN_FILENAME_TAG_PPI = 10.0  # v1.0.1: a "<W>x<H>" filename tag implying <10 px/square is a pixel size, not a grid
MAX_ABS_PIXEL_COORD = 1e9  # v1.0.1: reject coordinates that overflow / are absurd after (grid - origin) * ppi

_GRID_TAG_RE = re.compile(r"(?:^|[_\-\s])(\d+(?:\.\d+)?)x(\d+(?:\.\d+)?)(?:[_\-\s](\d+)(?:ppi|px))?(?:$|[_\-\s])", re.I)
_PPI_TAG_RE = re.compile(r"(?:^|[_\-\s])(\d+)(?:ppi|px)(?:$|[_\-\s])", re.I)


def _require_finite_number(val: Any, field_name: str) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise VTTPackError(
            ERR_INVALID_NUMERIC,
            f"Expected finite number for {field_name}, got {type(val).__name__}.",
            EXIT_INPUT_ERROR,
            {"field": field_name},
        )
    try:
        f = float(val)
    except OverflowError:
        f = math.inf
    if not math.isfinite(f):
        raise VTTPackError(
            ERR_INVALID_NUMERIC,
            f"Non-finite number rejected for {field_name}: {val!r}",
            EXIT_INPUT_ERROR,
            {"field": field_name},
        )
    return f


def _grid_to_px(value: Any, origin: float, ppi: float, field_name: str) -> int:
    """(grid - origin) * ppi -> int pixel, rejecting non-finite/overflowing results cleanly (v1.0.1)."""
    g = _require_finite_number(value, field_name)
    v = (g - origin) * ppi
    if not math.isfinite(v) or abs(v) > MAX_ABS_PIXEL_COORD:
        raise VTTPackError(
            ERR_INVALID_NUMERIC,
            f"Coordinate {field_name}={value!r} is out of range after pixel conversion.",
            EXIT_INPUT_ERROR,
            {"field": field_name},
        )
    return int(round(v))


def _normalize_hex_color(raw: Any) -> str:
    if not isinstance(raw, str):
        return "#ffffff"
    s = raw.strip().lstrip("#").lower()
    if len(s) == 8 and all(c in "0123456789abcdef" for c in s):
        # Dungeondraft AARRGGBB -> #rrggbb
        return "#" + s[2:]
    if len(s) == 6 and all(c in "0123456789abcdef" for c in s):
        return "#" + s
    return "#ffffff"


def _open_image_safe(data: bytes, source_label: str, budget: InputBudget) -> tuple[Image.Image, str]:
    """Decode a still image with bounded dimensions and no global Pillow changes."""
    try:
        with Image.open(io.BytesIO(data), formats=("PNG", "JPEG", "WEBP")) as image:
            w, h = image.size
            if not 0 < w * h <= MAX_IMAGE_PIXELS or max(w, h) > MAX_EDGE:
                raise VTTPackError(
                    ERR_IMAGE_TOO_LARGE,
                    f"Image {w}x{h} exceeds {MAX_EDGE:,} px per edge or {MAX_IMAGE_PIXELS:,} pixels.",
                )
            if getattr(image, "n_frames", 1) != 1:
                raise VTTPackError(ERR_INVALID_IMAGE_PAYLOAD, "Only still maps are supported.")
            budget.charge_pixels(w * h)
            image.load()
            # Normalize transparency before dropping container metadata.
            mode = "RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB"
            work = image.convert(mode)
            work.info.clear()
            return work, str(image.format)
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise VTTPackError(ERR_IMAGE_TOO_LARGE, "Image exceeds the decoder limit.") from exc
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, OverflowError) as exc:
        raise VTTPackError(
            ERR_INVALID_IMAGE_PAYLOAD,
            f"Cannot decode a still PNG, JPEG or WebP image in {source_label!r}.",
        ) from exc


def _grid_dimensions(cols: float, rows: float, ppi: float) -> tuple[int, int]:
    # A generous bound prevents arithmetic overflow even when the caller
    # asks to inspect a resolution mismatch rather than reject it.
    if not (0 < cols <= MAX_EDGE and 0 < rows <= MAX_EDGE and 1 <= ppi <= MAX_EDGE):
        raise VTTPackError(ERR_INVALID_RESOLUTION, f"Grid dimensions must be positive and at most {MAX_EDGE}; "
                                                    f"pixels per grid must be 1..{MAX_EDGE}.")
    w, h = round(cols * ppi), round(rows * ppi)
    if min(w, h) < 1:
        raise VTTPackError(ERR_INVALID_RESOLUTION, "Grid must cover at least one pixel on each axis.")
    return w, h


@dataclass
class NormalizedGeometrySummary:
    los_segment_count: int = 0
    object_los_segment_count: int = 0
    portal_count: int = 0
    portal_closed_count: int = 0
    portal_open_count: int = 0
    pruned_degenerate_count: int = 0
    oob_wall_count: int = 0
    malformed_portal_count: int = 0
    light_count: int = 0
    baked_lighting: bool = False
    los_segments_px: list[list[int]] = field(default_factory=list)
    object_los_segments_px: list[list[int]] = field(default_factory=list)
    portal_segments_px: list[dict[str, Any]] = field(default_factory=list)
    lights_px: list[dict[str, Any]] = field(default_factory=list)

    @property
    def total_valid_wall_segments(self) -> int:
        return self.los_segment_count + self.object_los_segment_count + self.portal_count

    def to_manifest_dict(self) -> dict[str, Any]:
        return {
            "los_segment_count": self.los_segment_count,
            "object_los_segment_count": self.object_los_segment_count,
            "portal_count": self.portal_count,
            "portal_closed_count": self.portal_closed_count,
            "portal_open_count": self.portal_open_count,
            "total_valid_wall_segments": self.total_valid_wall_segments,
            "pruned_degenerate_count": self.pruned_degenerate_count,
            "oob_wall_count": self.oob_wall_count,
            "malformed_portal_count": self.malformed_portal_count,
            "light_count": self.light_count,
            "baked_lighting": self.baked_lighting,
            "first_los_px": self.los_segments_px[0] if self.los_segments_px else None,
            "first_light_px": (
                [self.lights_px[0]["x"], self.lights_px[0]["y"]] if self.lights_px else None
            ),
            "light_colors_normalized": [lt["color"] for lt in self.lights_px],
        }


@dataclass
class ParsedMap:
    source_path: Path
    source_kind: str  # "uvtt" or "raster"
    raw_stem: str
    safe_stem: str
    width_px: int
    height_px: int
    map_origin_x: float
    map_origin_y: float
    map_size_x: float
    map_size_y: float
    pixels_per_grid: float
    image: Image.Image
    source_image_format: str
    source_file_bytes: int
    raw_image_bytes: int
    uvtt_payload: dict[str, Any] | None = None
    geometry: NormalizedGeometrySummary | None = None
    warnings: list[WarningEntry] = field(default_factory=list)
    paired_variants: list[dict[str, Any]] = field(default_factory=list)


def _check_raster_and_platform_qa(
    width_px: int,
    height_px: int,
    map_size_x: float,
    map_size_y: float,
    ppi: float,
    source_label: str,
    warnings: list[WarningEntry],
) -> None:
    """Emit local preset and texture-size advisories, not upload or device guarantees."""
    if ppi < 140.0 - 1e-6:
        warnings.append(
            WarningEntry(
                WARN_ROLL20_MARKETPLACE_LOW_PPI,
                f"Source resolution is {ppi:g} px/grid (< 140 px/grid marketplace preset recommendation).",
                source=source_label,
                details={"pixels_per_grid": ppi, "recommended_ppi": 140},
            )
        )
    if (width_px % 70 != 0) or (height_px % 70 != 0):
        warnings.append(
            WarningEntry(
                WARN_ROLL20_MARKETPLACE_NOT_DIVISIBLE_70,
                f"Dimensions {width_px}x{height_px} are not evenly divisible by the local 70 px grid.",
                source=source_label,
                details={"width_px": width_px, "height_px": height_px},
            )
        )
    if map_size_x > 30.0 + 1e-6 or map_size_y > 30.0 + 1e-6:
        warnings.append(
            WarningEntry(
                WARN_ROLL20_MARKETPLACE_OVERSIZED_GRID,
                f"Grid size {map_size_x:g}x{map_size_y:g} exceeds the local 30x30 recommendation; consider subdivisions or lower PPI for player performance.",
                source=source_label,
                details={"map_size_x": map_size_x, "map_size_y": map_size_y},
            )
        )
    max_dim = max(width_px, height_px)
    if max_dim > 16384:
        warnings.append(
            WarningEntry(
                WARN_WEBGL_TEXTURE_OVER_16384,
                f"Dimension {width_px}x{height_px} exceeds the local 16,384 px texture advisory.",
                source=source_label,
                details={"max_dim_px": max_dim},
            )
        )
    elif max_dim > 8192:
        warnings.append(
            WarningEntry(
                WARN_WEBGL_TEXTURE_OVER_8192,
                f"Dimension {width_px}x{height_px} exceeds 8,192 px; some player GPUs cap WebGL textures at 8,192 px.",
                source=source_label,
                details={"max_dim_px": max_dim},
            )
        )
    elif max_dim > 4096:
        warnings.append(
            WarningEntry(
                WARN_WEBGL_TEXTURE_OVER_4096,
                f"Dimension {width_px}x{height_px} exceeds 4,096 px; older laptops/mobile browsers may experience WebGL texture limits.",
                source=source_label,
                details={"max_dim_px": max_dim},
            )
        )


def _process_polylines(
    polylines: Any,
    origin_x: float,
    origin_y: float,
    ppi: float,
    width_px: int,
    height_px: int,
    label: str,
    source_label: str,
    warnings: list[WarningEntry],
) -> tuple[list[list[int]], int, int]:
    """Expand UVTT polylines into origin-subtracted pixel segments [x0, y0, x1, y1]."""
    if polylines is None:
        return [], 0, 0
    if not isinstance(polylines, list):
        raise VTTPackError(
            ERR_SCHEMA_MISSING_FIELD,
            f"Field {label} must be a list in {source_label}.",
            EXIT_INPUT_ERROR,
            {"field": label},
        )

    valid_segments: list[list[int]] = []
    pruned = 0
    oob = 0

    for poly_idx, poly in enumerate(polylines):
        if not isinstance(poly, list):
            pruned += 1
            continue
        if len(poly) < 2:
            pruned += 1
            continue
        pts: list[tuple[int, int]] = []
        for pt_idx, pt in enumerate(poly):
            if not isinstance(pt, dict) or "x" not in pt or "y" not in pt:
                raise VTTPackError(
                    ERR_SCHEMA_MISSING_FIELD,
                    f"Malformed point in {label}[{poly_idx}][{pt_idx}] of {source_label}.",
                    EXIT_INPUT_ERROR,
                )
            px = _grid_to_px(pt["x"], origin_x, ppi, f"{label}[{poly_idx}][{pt_idx}].x")
            py = _grid_to_px(pt["y"], origin_y, ppi, f"{label}[{poly_idx}][{pt_idx}].y")
            pts.append((px, py))

        for i in range(len(pts) - 1):
            x0, y0 = pts[i]
            x1, y1 = pts[i + 1]
            if x0 == x1 and y0 == y1:
                pruned += 1
                continue
            if x0 < 0 or x0 > width_px or y0 < 0 or y0 > height_px or x1 < 0 or x1 > width_px or y1 < 0 or y1 > height_px:
                oob += 1
            valid_segments.append([x0, y0, x1, y1])

    return valid_segments, pruned, oob


def parse_uvtt_file(
    path: Path,
    *,
    allow_dimension_mismatch: bool = False,
    max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES,
    map_name_override: str | None = None,
    budget: InputBudget | None = None,
) -> ParsedMap:
    """Parse and validate a .dd2vtt / .uvtt / .df2vtt file."""
    raw_stem = map_name_override if map_name_override is not None else path.stem
    safe_stem, was_sanitized = sanitize_output_stem(raw_stem)
    budget = budget or InputBudget()
    raw = read_input(path, max_input_bytes, budget)
    file_size = len(raw)
    data = read_json(raw)
    del raw

    if not isinstance(data, dict):
        raise VTTPackError(
            ERR_SCHEMA_MISSING_FIELD,
            f"Top-level UVTT JSON in {path.name} must be an object.",
            EXIT_INPUT_ERROR,
        )

    warnings: list[WarningEntry] = []
    if was_sanitized:
        warnings.append(
            WarningEntry(
                WARN_STEM_SANITIZED,
                f"Sanitized output stem from {raw_stem!r} to {safe_stem!r} for cross-platform safety.",
                source=path.name,
            )
        )

    if "resolution" not in data or not isinstance(data["resolution"], dict):
        raise VTTPackError(
            ERR_SCHEMA_MISSING_FIELD,
            f"Missing required 'resolution' object in {path.name}.",
            EXIT_INPUT_ERROR,
            {"field": "resolution"},
        )
    if "image" not in data or not isinstance(data["image"], str) or not data["image"].strip():
        raise VTTPackError(
            ERR_SCHEMA_MISSING_FIELD,
            f"Missing required Base64 'image' field in {path.name}.",
            EXIT_INPUT_ERROR,
            {"field": "image"},
        )

    res = data["resolution"]
    if "map_size" not in res or not isinstance(res["map_size"], dict):
        raise VTTPackError(
            ERR_SCHEMA_MISSING_FIELD,
            f"Missing required 'resolution.map_size' in {path.name}.",
            EXIT_INPUT_ERROR,
            {"field": "resolution.map_size"},
        )
    if "pixels_per_grid" not in res:
        raise VTTPackError(
            ERR_SCHEMA_MISSING_FIELD,
            f"Missing required 'resolution.pixels_per_grid' in {path.name}.",
            EXIT_INPUT_ERROR,
            {"field": "resolution.pixels_per_grid"},
        )

    map_size_x = _require_finite_number(res["map_size"].get("x"), "resolution.map_size.x")
    map_size_y = _require_finite_number(res["map_size"].get("y"), "resolution.map_size.y")
    ppi = _require_finite_number(res["pixels_per_grid"], "resolution.pixels_per_grid")
    if map_size_x <= 0.0 or map_size_y <= 0.0 or ppi <= 0.0:
        raise VTTPackError(
            ERR_INVALID_RESOLUTION,
            f"Resolution must have positive map_size and pixels_per_grid (got size={map_size_x}x{map_size_y}, ppi={ppi}).",
            EXIT_INPUT_ERROR,
            {"map_size_x": map_size_x, "map_size_y": map_size_y, "pixels_per_grid": ppi},
        )

    origin = res.get("map_origin", {"x": 0.0, "y": 0.0})
    if not isinstance(origin, dict):
        raise VTTPackError(
            ERR_SCHEMA_MISSING_FIELD,
            f"'resolution.map_origin' must be an object in {path.name}.",
            EXIT_INPUT_ERROR,
        )
    origin_x = _require_finite_number(origin.get("x", 0.0), "resolution.map_origin.x")
    origin_y = _require_finite_number(origin.get("y", 0.0), "resolution.map_origin.y")

    exp_w, exp_h = _grid_dimensions(map_size_x, map_size_y, ppi)

    # Decode Base64 image
    img_b64 = data["image"].strip()
    if "," in img_b64 and img_b64[:11].lower() == "data:image/":
        img_b64 = img_b64.split(",", 1)[1]
    try:
        raw_img_bytes = base64.b64decode(img_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise VTTPackError(
            ERR_INVALID_IMAGE_PAYLOAD,
            f"Invalid Base64 image payload in {path.name}: {exc}",
            EXIT_INPUT_ERROR,
            {"file": path.name},
        ) from exc

    img, img_fmt = _open_image_safe(raw_img_bytes, path.name, budget)
    width_px, height_px = img.size

    # Verify decoded dimensions vs header expectation (+/- 1 px tolerance)
    if abs(width_px - exp_w) > 1 or abs(height_px - exp_h) > 1:
        msg = (
            f"Image dimensions {width_px}x{height_px} do not match UVTT header "
            f"{map_size_x:g}x{map_size_y:g} @ {ppi:g} ppi (expected {exp_w}x{exp_h})."
        )
        if allow_dimension_mismatch:
            warnings.append(
                WarningEntry(
                    WARN_GRID_DIMENSION_MISMATCH,
                    msg,
                    source=path.name,
                    details={"actual": [width_px, height_px], "expected": [exp_w, exp_h]},
                )
            )
        else:
            raise VTTPackError(
                ERR_GRID_DIMENSION_MISMATCH,
                msg,
                EXIT_QA_GATE_FAILED,
                {"actual": [width_px, height_px], "expected": [exp_w, exp_h]},
            )

    if file_size > LARGE_UVTT_BYTES:
        warnings.append(
            WarningEntry(
                WARN_LARGE_UVTT,
                f"Source UVTT file is {file_size / 1_000_000:.2f} MB (over the local 20 MB advisory threshold); use uvtt_slim export to repack.",
                source=path.name,
                details={"source_bytes": file_size},
            )
        )

    # Normalize & audit walls, object walls, portals, and lights
    los_segs, pruned_los, oob_los = _process_polylines(
        data.get("line_of_sight", []), origin_x, origin_y, ppi, width_px, height_px, "line_of_sight", path.name, warnings
    )
    obj_segs, pruned_obj, oob_obj = _process_polylines(
        data.get("objects_line_of_sight", []),
        origin_x,
        origin_y,
        ppi,
        width_px,
        height_px,
        "objects_line_of_sight",
        path.name,
        warnings,
    )

    total_pruned = pruned_los + pruned_obj
    total_oob = oob_los + oob_obj

    portals_raw = data.get("portals", [])
    if portals_raw is None:
        portals_raw = []
    if not isinstance(portals_raw, list):
        raise VTTPackError(ERR_SCHEMA_MISSING_FIELD, f"'portals' must be a list in {path.name}.", EXIT_INPUT_ERROR)

    portal_segs: list[dict[str, Any]] = []
    portal_closed = 0
    portal_open = 0
    malformed_portals = 0
    for pidx, portal in enumerate(portals_raw):
        if not isinstance(portal, dict) or not isinstance(portal.get("bounds"), list) or len(portal["bounds"]) < 2:
            malformed_portals += 1
            continue
        b0, b1 = portal["bounds"][0], portal["bounds"][1]
        if not isinstance(b0, dict) or not isinstance(b1, dict) or "x" not in b0 or "y" not in b0 or "x" not in b1 or "y" not in b1:
            malformed_portals += 1
            continue
        x0 = _grid_to_px(b0["x"], origin_x, ppi, f"portals[{pidx}].bounds[0].x")
        y0 = _grid_to_px(b0["y"], origin_y, ppi, f"portals[{pidx}].bounds[0].y")
        x1 = _grid_to_px(b1["x"], origin_x, ppi, f"portals[{pidx}].bounds[1].x")
        y1 = _grid_to_px(b1["y"], origin_y, ppi, f"portals[{pidx}].bounds[1].y")
        if x0 == x1 and y0 == y1:
            total_pruned += 1
            continue
        if x0 < 0 or x0 > width_px or y0 < 0 or y0 > height_px or x1 < 0 or x1 > width_px or y1 < 0 or y1 > height_px:
            total_oob += 1
        closed = bool(portal.get("closed", True))
        if closed:
            portal_closed += 1
        else:
            portal_open += 1
        portal_segs.append({"c": [x0, y0, x1, y1], "closed": closed})

    if total_pruned > 0:
        warnings.append(
            WarningEntry(
                WARN_DEGENERATE_WALL_PRUNED,
                f"Excluded {total_pruned} degenerate segments from QA counts; the UVTT is unchanged by default.",
                source=path.name,
                details={"pruned_count": total_pruned},
            )
        )
    if total_oob > 0:
        warnings.append(
            WarningEntry(
                WARN_WALL_OUT_OF_BOUNDS,
                f"Detected {total_oob} wall/portal segment(s) with coordinates outside [0, {width_px}] x [0, {height_px}].",
                source=path.name,
                details={"oob_count": total_oob},
            )
        )
    if malformed_portals > 0:
        warnings.append(
            WarningEntry(
                WARN_MALFORMED_PORTAL_SKIPPED,
                f"Excluded {malformed_portals} malformed portals from QA counts; retained in UVTT.",
                source=path.name,
                details={"malformed_portal_count": malformed_portals},
            )
        )

    lights_raw = data.get("lights", [])
    if lights_raw is None:
        lights_raw = []
    if not isinstance(lights_raw, list):
        raise VTTPackError(ERR_SCHEMA_MISSING_FIELD, f"'lights' must be a list in {path.name}.", EXIT_INPUT_ERROR)

    lights_px: list[dict[str, Any]] = []
    for lidx, lt in enumerate(lights_raw):
        if not isinstance(lt, dict) or not isinstance(lt.get("position"), dict):
            raise VTTPackError(ERR_SCHEMA_MISSING_FIELD, f"Malformed light at lights[{lidx}] in {path.name}.", EXIT_INPUT_ERROR)
        lx = _grid_to_px(lt["position"].get("x"), origin_x, ppi, f"lights[{lidx}].position.x")
        ly = _grid_to_px(lt["position"].get("y"), origin_y, ppi, f"lights[{lidx}].position.y")
        lrange = _require_finite_number(lt.get("range", 0.0), f"lights[{lidx}].range")
        lintensity = _require_finite_number(lt.get("intensity", 1.0), f"lights[{lidx}].intensity")
        lights_px.append(
            {
                "x": lx,
                "y": ly,
                "range_grid": lrange,
                "intensity": lintensity,
                "color": _normalize_hex_color(lt.get("color")),
                "shadows": bool(lt.get("shadows", True)),
            }
        )

    env = data.get("environment", {})
    baked_lighting = bool(env.get("baked_lighting", False)) if isinstance(env, dict) else False
    if baked_lighting and len(lights_px) > 0:
        warnings.append(
            WarningEntry(
                WARN_BAKED_LIGHTING_WITH_LIGHTS,
                f"UVTT has baked_lighting=true alongside {len(lights_px)} dynamic light(s); VTT imports may appear doubly bright unless lights or baked image are adjusted.",
                source=path.name,
                details={"light_count": len(lights_px)},
            )
        )

    _check_raster_and_platform_qa(width_px, height_px, map_size_x, map_size_y, ppi, path.name, warnings)

    geom = NormalizedGeometrySummary(
        los_segment_count=len(los_segs),
        object_los_segment_count=len(obj_segs),
        portal_count=len(portal_segs),
        portal_closed_count=portal_closed,
        portal_open_count=portal_open,
        pruned_degenerate_count=total_pruned,
        oob_wall_count=total_oob,
        malformed_portal_count=malformed_portals,
        light_count=len(lights_px),
        baked_lighting=baked_lighting,
        los_segments_px=los_segs,
        object_los_segments_px=obj_segs,
        portal_segments_px=portal_segs,
        lights_px=lights_px,
    )

    return ParsedMap(
        source_path=path,
        source_kind="uvtt",
        raw_stem=raw_stem,
        safe_stem=safe_stem,
        width_px=width_px,
        height_px=height_px,
        map_origin_x=origin_x,
        map_origin_y=origin_y,
        map_size_x=map_size_x,
        map_size_y=map_size_y,
        pixels_per_grid=ppi,
        image=img,
        source_image_format=img_fmt,
        source_file_bytes=file_size,
        raw_image_bytes=len(raw_img_bytes),
        uvtt_payload=data,
        geometry=geom,
        warnings=warnings,
    )


def infer_grid_from_filename_or_args(
    stem: str,
    width_px: int,
    height_px: int,
    *,
    grid_cols: float | None = None,
    grid_rows: float | None = None,
    ppi: float | None = None,
    notes: list[str] | None = None,
) -> tuple[float, float, float]:
    """Resolve (map_size_x, map_size_y, pixels_per_grid) for standalone raster battlemaps.

    v1.0.1: explicit values must be finite; a filename "<W>x<H>" tag that would imply fewer than
    MIN_FILENAME_TAG_PPI px per square (e.g. "Forest_1920x1080") is treated as a pixel size and ignored.
    If ``notes`` is given, ``"assumed"`` is appended when the grid came from the deterministic fallback
    guess (no explicit args, no usable filename tag) so callers can warn that print scale is unverified.
    """
    for _val, _name in ((grid_cols, "--grid-cols"), (grid_rows, "--grid-rows"), (ppi, "--ppi")):
        if _val is not None:
            _require_finite_number(_val, _name)
    if (grid_cols is None) != (grid_rows is None):
        raise VTTPackError(ERR_INVALID_RESOLUTION, "Provide both --grid-cols and --grid-rows.")
    cols, rows, res_ppi = grid_cols, grid_rows, ppi
    if cols is None and ppi is None:
        match = _GRID_TAG_RE.search(stem)
        if match:
            x, y = float(match[1]), float(match[2])
            if min(x, y) > 0 and min(width_px / x, height_px / y) >= MIN_FILENAME_TAG_PPI:
                cols, rows = x, y
            elif notes is not None:
                notes.append("ignored_pixel_size_tag")
        tag = _PPI_TAG_RE.search(stem)
        if tag:
            res_ppi = float(tag[1])
    if cols is not None and rows is not None:
        if min(cols, rows) <= 0:
            raise VTTPackError(ERR_INVALID_RESOLUTION, "Grid dimensions must be positive.")
        if res_ppi is None:
            res_ppi = width_px / cols if cols >= rows else height_px / rows
        w, h = _grid_dimensions(cols, rows, res_ppi)
        if abs(w - width_px) > 1 or abs(h - height_px) > 1:
            raise VTTPackError(
                ERR_GRID_DIMENSION_MISMATCH,
                f"Grid implies {w}x{h} px, not {width_px}x{height_px} px. Check --ppi and the grid dimensions.",
                EXIT_QA_GATE_FAILED,
            )
        return cols, rows, res_ppi

    if res_ppi is not None:
        if not 1 <= res_ppi <= MAX_EDGE:
            raise VTTPackError(ERR_INVALID_RESOLUTION, f"Pixels per grid must be 1..{MAX_EDGE}.")
        return width_px / res_ppi, height_px / res_ppi, res_ppi

    # Sensible deterministic fallback: if evenly divisible by 140 use 140, else 70 if divisible by 70, else 140
    if notes is not None:
        notes.append("assumed")
    if width_px % 140 == 0 and height_px % 140 == 0:
        default_ppi = 140.0
    elif width_px % 70 == 0 and height_px % 70 == 0:
        default_ppi = 70.0
    else:
        default_ppi = 140.0
    return round(width_px / default_ppi, 4), round(height_px / default_ppi, 4), default_ppi


def parse_raster_file(
    path: Path,
    *,
    grid_cols: float | None = None,
    grid_rows: float | None = None,
    ppi: float | None = None,
    max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES,
    map_name_override: str | None = None,
    budget: InputBudget | None = None,
) -> ParsedMap:
    """Parse a standalone raster map (PNG/JPG/WebP) with grid metadata from CLI or filename."""
    raw_stem = map_name_override if map_name_override is not None else path.stem
    safe_stem, was_sanitized = sanitize_output_stem(raw_stem)
    budget = budget or InputBudget()
    raw_bytes = read_input(path, max_input_bytes, budget)
    file_size = len(raw_bytes)
    img, img_fmt = _open_image_safe(raw_bytes, path.name, budget)
    width_px, height_px = img.size

    grid_notes: list[str] = []
    map_size_x, map_size_y, resolved_ppi = infer_grid_from_filename_or_args(
        path.stem, width_px, height_px, grid_cols=grid_cols, grid_rows=grid_rows, ppi=ppi, notes=grid_notes
    )

    warnings: list[WarningEntry] = []
    if was_sanitized:
        warnings.append(
            WarningEntry(
                WARN_STEM_SANITIZED,
                f"Sanitized output stem from {raw_stem!r} to {safe_stem!r} for cross-platform safety.",
                source=path.name,
            )
        )
    if "assumed" in grid_notes:
        extra = " (a pixel-size tag like 1920x1080 in the filename was ignored)" if "ignored_pixel_size_tag" in grid_notes else ""
        warnings.append(
            WarningEntry(
                WARN_GRID_ASSUMED,
                f"No grid size in filename or arguments{extra}; ASSUMED {resolved_ppi:g} px/square "
                f"({map_size_x:g}x{map_size_y:g} squares). Print scale is unverified - pass --ppi or "
                f"--grid-cols/--grid-rows, or name the file like Map_20x15_140ppi.png.",
                source=path.name,
                details={"assumed_ppi": resolved_ppi, "map_size_sq": [map_size_x, map_size_y]},
            )
        )
    _check_raster_and_platform_qa(width_px, height_px, map_size_x, map_size_y, resolved_ppi, path.name, warnings)

    return ParsedMap(
        source_path=path,
        source_kind="raster",
        raw_stem=raw_stem,
        safe_stem=safe_stem,
        width_px=width_px,
        height_px=height_px,
        map_origin_x=0.0,
        map_origin_y=0.0,
        map_size_x=map_size_x,
        map_size_y=map_size_y,
        pixels_per_grid=resolved_ppi,
        image=img,
        source_image_format=img_fmt,
        source_file_bytes=file_size,
        raw_image_bytes=len(raw_bytes),
        uvtt_payload=None,
        geometry=None,
        warnings=warnings,
    )
