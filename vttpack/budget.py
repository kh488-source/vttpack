"""Local raster presets and whole-file byte budgeting for repacked UVTT maps."""
from __future__ import annotations

import base64
import copy
import io
import json
from dataclasses import dataclass
from typing import Any, Callable

from PIL import Image

from .errors import (
    ERR_BUDGET_EXCEEDED,
    EXIT_QA_GATE_FAILED,
    WARN_DOWNSCALED_FOR_BUDGET,
    VTTPackError,
    WarningEntry,
)

# Compatibility names for local budgets, not claims about current vendor policy.
ROLL20_PROFILES = {
    "roll20_marketplace": 10_000_000,
    "roll20_web_fast": 5_000_000,
    "roll20_free": 19_000_000,
    "roll20_plus": 48_000_000,
    "roll20_pro": 95_000_000,
}

DOWNSCALE_PPI_LADDER = (140, 100, 70)
MARKETPLACE_PPI_LADDER = (140, 70)


@dataclass
class EncodedBudgetResult:
    data: bytes
    ext: str  # ".jpg" or ".webp"
    format_name: str  # "JPEG" or "WEBP"
    quality: int
    byte_size: int
    cap_bytes: int
    width_px: int
    height_px: int
    original_ppi: float
    final_ppi: float
    downscaled: bool
    probes_evaluated: int
    exact_scan_used: bool


def flatten_to_rgb(img: Image.Image, background: tuple[int, int, int] = (0, 0, 0)) -> Image.Image:
    """Flatten RGBA/LA/P/CMYK onto a solid background (default black for VTT JPEGs; print uses white)."""
    if img.mode == "RGB":
        return img
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, background)
        bg.paste(rgba, mask=rgba.split()[3])
        return bg
    return img.convert("RGB")


def encode_image_bytes(img: Image.Image, fmt: str, quality: int) -> bytes:
    """Deterministically encode an image as JPEG or WebP."""
    buf = io.BytesIO()
    if fmt == "JPEG":
        rgb = flatten_to_rgb(img)
        rgb.save(buf, format="JPEG", quality=int(quality), optimize=True, subsampling=2)
    elif fmt == "WEBP":
        work = img if img.mode in ("RGB", "RGBA") else img.convert("RGBA")
        work.save(buf, format="WEBP", quality=int(quality), method=4)
    else:
        raise ValueError(f"Unsupported encoder format: {fmt}")
    return buf.getvalue()


def optimize_quality_non_monotonic_safe(
    encode_fn: Callable[[int], bytes],
    cap_bytes: int,
    q_min: int = 55,
    q_max: int = 92,
    *,
    upward_guard_span: int = 8,
    exact_scan: bool = False,
) -> tuple[int, bytes, int] | None:
    """Find a high integer quality q* in [q_min, q_max] whose encoded payload <= cap_bytes.

    The returned payload ALWAYS satisfies len(payload) <= cap_bytes.
    1. Checks q_max first (trivially optimal in 1 call if it fits).
    2. Brackets via binary search over [q_min, q_max].
    3. Checks the upward neighborhood [q_bs+1 .. min(q_max-1, q_bs + upward_guard_span)].

    Real encoder sizes may be non-monotonic. The default is a heuristic;
    exact_scan chooses the highest passing integer. Cache only the best
    payload, not every near-cap image. Exhaust before declaring failure.
    """
    tried: set[int] = set()
    best: tuple[int, bytes] | None = None

    def fits(q: int) -> bool:
        nonlocal best
        tried.add(q)
        payload = encode_fn(q)
        if len(payload) > cap_bytes:
            return False
        if best is None or q > best[0]:
            best = q, payload
        return True

    if not fits(q_max) and not exact_scan:
        lo, hi = q_min, q_max - 1
        while lo <= hi:
            mid = (lo + hi) // 2
            if fits(mid):
                lo = mid + 1
            else:
                hi = mid - 1

    if best is None:
        for q in range(q_max - 1, q_min - 1, -1):
            if q not in tried and fits(q):
                break
    elif best[0] != q_max:
        upper = min(q_max - 1, best[0] + upward_guard_span)
        for q in range(upper, best[0], -1):
            if q not in tried and fits(q):
                break

    if best is None:
        return None
    return best[0], best[1], len(tried)


def export_budgeted_image(
    img: Image.Image,
    *,
    map_size_x: float,
    map_size_y: float,
    source_ppi: float,
    cap_bytes: int,
    fmt: str = "JPEG",
    q_min: int = 55,
    q_max: int = 92,
    allow_downscale: bool = False,
    exact_scan: bool = False,
    source_label: str = "",
    warnings_out: list[WarningEntry] | None = None,
    ppi_ladder: tuple[int, ...] = DOWNSCALE_PPI_LADDER,
) -> EncodedBudgetResult:
    """Fit the local byte cap, optionally trying lower resolutions on a grid ladder."""
    ext = ".jpg" if fmt == "JPEG" else ".webp"

    # Attempt 1: Native resolution
    res = optimize_quality_non_monotonic_safe(
        lambda q: encode_image_bytes(img, fmt, q),
        cap_bytes=cap_bytes,
        q_min=q_min,
        q_max=q_max,
        exact_scan=exact_scan,
    )
    if res is not None:
        q_star, payload, probes = res
        return EncodedBudgetResult(
            data=payload,
            ext=ext,
            format_name=fmt,
            quality=q_star,
            byte_size=len(payload),
            cap_bytes=cap_bytes,
            width_px=img.size[0],
            height_px=img.size[1],
            original_ppi=source_ppi,
            final_ppi=source_ppi,
            downscaled=False,
            probes_evaluated=probes,
            exact_scan_used=exact_scan,
        )

    # Record native q_min size for diagnostics
    native_min_bytes = len(encode_image_bytes(img, fmt, q_min))

    if allow_downscale:
        total_probes = (q_max - q_min + 1) + 1
        candidate_ppis = [p for p in ppi_ladder if p < source_ppi - 1e-6]
        if not candidate_ppis and source_ppi > 35 and ppi_ladder == DOWNSCALE_PPI_LADDER:
            candidate_ppis = [max(35, int(round(source_ppi * 0.5)))]
        for step_ppi in candidate_ppis:
            new_w = max(1, int(round(map_size_x * step_ppi)))
            new_h = max(1, int(round(map_size_y * step_ppi)))
            if new_w > img.width or new_h > img.height or (new_w, new_h) == img.size:
                continue
            if ppi_ladder == MARKETPLACE_PPI_LADDER and (new_w % 70 or new_h % 70):
                continue
            resized = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
            step_res = optimize_quality_non_monotonic_safe(
                lambda q, im=resized: encode_image_bytes(im, fmt, q),
                cap_bytes=cap_bytes,
                q_min=q_min,
                q_max=q_max,
                exact_scan=exact_scan,
            )
            if step_res is None:
                total_probes += q_max - q_min + 1
            else:
                q_star, payload, probes = step_res
                total_probes += probes
                if warnings_out is not None:
                    warnings_out.append(
                        WarningEntry(
                            WARN_DOWNSCALED_FOR_BUDGET,
                            f"Downscaled {source_label} from {source_ppi:g} to {step_ppi} px/grid ({new_w}x{new_h}) to satisfy {cap_bytes:,} B cap (q={q_star}, {len(payload):,} B).",
                            source=source_label,
                            details={
                                "original_ppi": source_ppi,
                                "final_ppi": step_ppi,
                                "cap_bytes": cap_bytes,
                                "byte_size": len(payload),
                                "quality": q_star,
                            },
                        )
                    )
                return EncodedBudgetResult(
                    data=payload,
                    ext=ext,
                    format_name=fmt,
                    quality=q_star,
                    byte_size=len(payload),
                    cap_bytes=cap_bytes,
                    width_px=new_w,
                    height_px=new_h,
                    original_ppi=source_ppi,
                    final_ppi=float(step_ppi),
                    downscaled=True,
                    probes_evaluated=total_probes,
                    exact_scan_used=exact_scan,
                )

    raise VTTPackError(
        ERR_BUDGET_EXCEEDED,
        (
            f"Cannot fit {source_label} under {cap_bytes:,} byte cap at {fmt} q_min={q_min} "
            f"(native q_min encode: {native_min_bytes:,} bytes, over by {native_min_bytes - cap_bytes:,} bytes). "
            f"Pass --allow-downscale or increase --max-bytes."
        ),
        EXIT_QA_GATE_FAILED,
        {
            "source": source_label,
            "cap_bytes": cap_bytes,
            "min_quality_bytes": native_min_bytes,
            "delta_bytes": native_min_bytes - cap_bytes,
            "format": fmt,
        },
    )


def build_slim_uvtt_bytes(
    uvtt_payload: dict[str, Any],
    img: Image.Image,
    *,
    image_format: str = "WEBP",
    default_quality: int = 85,
    max_total_bytes: int | None = 19_000_000,
    prune_degenerate_walls: bool = False,
    exact_scan: bool = False,
    source_label: str = "",
) -> tuple[bytes, int, int]:
    """Repack a UVTT JSON payload with an optimized embedded image under an optional total-file cap.

    Preserves the parsed UVTT resolution, map_origin, walls, objects_line_of_sight, portals,
    environment, and lights. Enforces byte cap on the FULL encoded UTF-8 .dd2vtt file
    (including JSON metadata and 33% Base64 expansion).

    Returns (encoded_json_bytes, chosen_quality, embedded_image_bytes).
    """
    base_doc = copy.deepcopy(uvtt_payload)

    if prune_degenerate_walls:
        for key in ("line_of_sight", "objects_line_of_sight"):
            polys = base_doc.get(key)
            if isinstance(polys, list):
                cleaned_polys = []
                for poly in polys:
                    if not isinstance(poly, list) or len(poly) < 2:
                        continue
                    dedup = [poly[0]]
                    for pt in poly[1:]:
                        prev = dedup[-1]
                        if pt.get("x") != prev.get("x") or pt.get("y") != prev.get("y"):
                            dedup.append(pt)
                    if len(dedup) >= 2:
                        cleaned_polys.append(dedup)
                base_doc[key] = cleaned_polys

    fmt = image_format.upper()
    if fmt == "JPG":
        fmt = "JPEG"

    def serialize_with_img(img_bytes: bytes) -> bytes:
        doc = dict(base_doc)
        doc["image"] = base64.b64encode(img_bytes).decode("ascii")
        # Compact deterministic JSON (no whitespace bloat, sorted keys for determinism)
        return json.dumps(doc, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")

    if fmt == "PNG":
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True, compress_level=9)
        img_bytes = buf.getvalue()
        out_bytes = serialize_with_img(img_bytes)
        if max_total_bytes is not None and len(out_bytes) > max_total_bytes:
            raise VTTPackError(
                ERR_BUDGET_EXCEEDED,
                f"Slim PNG UVTT ({len(out_bytes):,} B) exceeds total UVTT cap ({max_total_bytes:,} B). Use WEBP or JPEG.",
                EXIT_QA_GATE_FAILED,
                {"source": source_label, "uvtt_bytes": len(out_bytes), "cap_bytes": max_total_bytes},
            )
        return out_bytes, 100, len(img_bytes)

    # Lossy WebP or JPEG inside UVTT
    if max_total_bytes is None:
        img_bytes = encode_image_bytes(img, fmt, default_quality)
        out_bytes = serialize_with_img(img_bytes)
        return out_bytes, default_quality, len(img_bytes)

    # Optimize quality against the FULL encoded .dd2vtt byte cap!
    last_img_len: dict[int, int] = {}

    def encode_full(q: int) -> bytes:
        ib = encode_image_bytes(img, fmt, q)
        last_img_len[q] = len(ib)
        return serialize_with_img(ib)

    floor = min(55, default_quality)
    res = optimize_quality_non_monotonic_safe(
        encode_full,
        cap_bytes=max_total_bytes,
        q_min=floor,
        q_max=default_quality,
        exact_scan=exact_scan,
    )
    if res is None:
        min_full = encode_full(floor)
        raise VTTPackError(
            ERR_BUDGET_EXCEEDED,
            f"Repacked {fmt} UVTT for {source_label} ({len(min_full):,} B at q={floor}) exceeds total UVTT cap ({max_total_bytes:,} B).",
            EXIT_QA_GATE_FAILED,
            {"source": source_label, "uvtt_bytes": len(min_full), "cap_bytes": max_total_bytes},
        )
    q_star, full_bytes, _ = res
    return full_bytes, q_star, last_img_len[q_star]
