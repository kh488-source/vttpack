"""Batch discovery, variant pairing, target execution, QA manifest, and deterministic ZIP builder."""
from __future__ import annotations

import csv
import hashlib
import io
import shutil
import json
import math
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image

from . import __version__
from .budget import (
    DOWNSCALE_PPI_LADDER,
    MARKETPLACE_PPI_LADDER,
    ROLL20_PROFILES,
    build_slim_uvtt_bytes,
    encode_image_bytes,
    export_budgeted_image,
)
from .errors import (
    ERR_GRID_REQUIRED,
    ERR_INPUT_TOO_LARGE,
    ERR_OUTPUT_TOO_LARGE,
    ERR_PRINT_PAGE_LIMIT,
    WARN_GRID_ASSUMED,
    ERR_INVALID_ARGS,
    ERR_NAME_COLLISION,
    ERR_NO_SUPPORTED_INPUTS,
    ERR_STRICT_WARNINGS,
    ERR_VARIANT_GRID_MISMATCH,
    EXIT_INPUT_ERROR,
    EXIT_QA_GATE_FAILED,
    WARN_VARIANT_GRID_MISMATCH,
    VTTPackError,
    WarningEntry,
)
from .limits import (
    InputBudget, MAX_BATCH_TILES, MAX_ENTRIES, MAX_MANIFEST_BYTES, MAX_OUTPUT_BYTES,
)
from .parser import (
    DEFAULT_MAX_INPUT_BYTES,
    RASTER_EXTENSIONS,
    UVTT_EXTENSIONS,
    ParsedMap,
    _open_image_safe,
    parse_raster_file,
    parse_uvtt_file,
)
from .pdf_tiler import compute_print_plan, generate_tiled_print_pdf
from .security import (
    check_new_directory,
    output_staging,
    read_input,
    require_link_free,
    ensure_safe_input_file,
    ensure_safe_zip_member_name,
    ensure_within_root,
    sanitize_output_stem,
)

from .verify import CHECKSUMS, CSV_MANIFEST, JSON_MANIFEST, checksum_text, file_digest, verify_release

ALL_TARGETS = (
    "uvtt_slim",
    "vtt_webp",
    "roll20_marketplace",
    "roll20_web_fast",
    "roll20_free",
    "roll20_plus",
    "roll20_pro",
    "custom",
    "print_letter",
    "print_a4",
)

DEFAULT_TARGETS = (
    "uvtt_slim",
    "vtt_webp",
    "roll20_web_fast",
    "print_letter",
    "print_a4",
)

_VARIANT_SUFFIX_RE = re.compile(
    r"^(.+?)[_\-\s]+(day|night|nuit|rain|snow|winter|summer|autumn|spring|grid|gridded|gridless|nogrid|dark|light|lit|unlit|blood|ruined|flooded|fog|sunset|dawn|dusk|alt\d*|v\d+|variant.*|night_.*|day_.*)$",
    re.I,
)

DETERMINISTIC_ZIP_DATE = (2026, 1, 1, 0, 0, 0)


@dataclass
class BuildConfig:
    targets: tuple[str, ...] = DEFAULT_TARGETS
    margin_in: float = 0.5
    overlap_in: float = 0.25
    include_index: bool = False
    allow_downscale: bool = False
    allow_dimension_mismatch: bool = False
    roll20_webp: bool = False
    max_bytes: int | None = None
    uvtt_image_format: str = "WEBP"
    uvtt_quality: int = 85
    uvtt_max_bytes: int | None = 19_000_000
    webp_quality: int = 85
    prune_degenerate_walls: bool = False
    tag_grid_in_name: bool = True
    exact_quality_scan: bool = False
    strict: bool = False
    create_zip: bool = False
    grid_cols: float | None = None
    grid_rows: float | None = None
    ppi: float | None = None
    max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES
    map_name_override: str | None = None


@dataclass
class OutputArtifact:
    map_stem: str
    variant_label: str
    target: str
    rel_path: str
    format_name: str
    byte_size: int
    cap_bytes: int | None
    quality: int | None
    width_px: int | None
    height_px: int | None
    final_ppi: float | None
    downscaled: bool
    page_count: int | None
    status: str  # "PASS" or "WARN"
    sha256: str
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "map_stem": self.map_stem,
            "variant": self.variant_label,
            "target": self.target,
            "rel_path": self.rel_path,
            "format": self.format_name,
            "byte_size": self.byte_size,
            "cap_bytes": self.cap_bytes,
            "quality": self.quality,
            "width_px": self.width_px,
            "height_px": self.height_px,
            "final_ppi": self.final_ppi,
            "downscaled": self.downscaled,
            "page_count": self.page_count,
            "status": self.status,
            "sha256": self.sha256,
        }
        if self.extra:
            d["extra"] = self.extra
        return d


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _format_grid_tag(map_size_x: float, map_size_y: float, ppi: float) -> str:
    def fmt_num(v: float) -> str:
        if abs(v - round(v)) < 1e-6:
            return str(int(round(v)))
        return f"{v:g}".replace(".", "p")

    return f"{fmt_num(map_size_x)}x{fmt_num(map_size_y)}_{fmt_num(ppi)}px"


def _discover_inputs(input_path: Path, cfg: BuildConfig) -> tuple[list[ParsedMap], list[WarningEntry]]:
    """Discover and parse UVTT base maps, paired sibling raster variants, and standalone rasters."""
    require_link_free(input_path)
    budget = InputBudget()
    if not input_path.exists():
        raise VTTPackError(ERR_NO_SUPPORTED_INPUTS, f"Input path does not exist: {input_path}", EXIT_INPUT_ERROR)

    if input_path.is_file():
        input_root = input_path.parent.resolve()
        ensure_safe_input_file(input_root, input_path)
        ext = input_path.suffix.lower()
        if ext in UVTT_EXTENSIONS:
            pm = parse_uvtt_file(
                input_path,
                allow_dimension_mismatch=cfg.allow_dimension_mismatch,
                max_input_bytes=cfg.max_input_bytes, budget=budget,
                map_name_override=cfg.map_name_override,
            )
            return [pm], list(pm.warnings)
        if ext in RASTER_EXTENSIONS:
            pm = parse_raster_file(
                input_path,
                grid_cols=cfg.grid_cols,
                grid_rows=cfg.grid_rows,
                ppi=cfg.ppi,
                max_input_bytes=cfg.max_input_bytes, budget=budget,
                map_name_override=cfg.map_name_override,
            )
            return [pm], list(pm.warnings)
        raise VTTPackError(
            ERR_NO_SUPPORTED_INPUTS,
            f"Unsupported input file extension: {input_path.name}",
            EXIT_INPUT_ERROR,
        )

    if not input_path.is_dir():
        raise VTTPackError(ERR_NO_SUPPORTED_INPUTS, f"Input path is neither a file nor directory: {input_path}", EXIT_INPUT_ERROR)

    input_root = input_path.resolve()
    if cfg.map_name_override is not None:
        raise VTTPackError(ERR_INVALID_ARGS, "--map-name applies only to a single input file.")
    entries = []
    for index, entry in enumerate(input_path.iterdir()):
        if index >= MAX_ENTRIES:
            raise VTTPackError(ERR_INPUT_TOO_LARGE, f"Use a folder with at most {MAX_ENTRIES} entries.")
        if not entry.name.startswith("."):
            entries.append(entry)
    entries.sort()

    uvtt_files: list[Path] = []
    raster_files: list[Path] = []
    for p in entries:
        if not p.is_symlink() and p.is_dir():
            continue
        # Validate symlink safety BEFORE inspecting extension or reading!
        ensure_safe_input_file(input_root, p)
        if not p.is_file():
            continue
        ext = p.suffix.lower()
        if ext in UVTT_EXTENSIONS:
            uvtt_files.append(p)
        elif ext in RASTER_EXTENSIONS:
            raster_files.append(p)

    if not uvtt_files and not raster_files:
        raise VTTPackError(
            ERR_NO_SUPPORTED_INPUTS,
            f"No supported .dd2vtt/.uvtt/.df2vtt or PNG/JPG/WebP files found in {input_path}.",
            EXIT_INPUT_ERROR,
        )

    parsed_maps: list[ParsedMap] = []
    global_warnings: list[WarningEntry] = []
    seen_safe_stems: dict[str, Path] = {}

    def register_stem(pm: ParsedMap) -> None:
        key = pm.safe_stem.lower()
        if key in seen_safe_stems:
            raise VTTPackError(
                ERR_NAME_COLLISION,
                f"Output stem collision: {pm.source_path.name!r} and {seen_safe_stems[key].name!r} both map to safe stem {pm.safe_stem!r}.",
                EXIT_INPUT_ERROR,
                {"stem": pm.safe_stem, "first": seen_safe_stems[key].name, "second": pm.source_path.name},
            )
        seen_safe_stems[key] = pm.source_path

    # 1. Parse all UVTT files first
    for uf in uvtt_files:
        pm = parse_uvtt_file(
            uf,
            allow_dimension_mismatch=cfg.allow_dimension_mismatch,
            max_input_bytes=cfg.max_input_bytes, budget=budget,
        )
        register_stem(pm)
        parsed_maps.append(pm)

    # 2. Pair sibling raster files to UVTT base maps by raw stem prefix
    unpaired_rasters: list[Path] = []
    uvtt_by_longest_stem = sorted(parsed_maps, key=lambda m: len(m.raw_stem), reverse=True)

    for rf in raster_files:
        matched_base: ParsedMap | None = None
        variant_suffix = ""
        for base in uvtt_by_longest_stem:
            if rf.stem.startswith(base.raw_stem + "_") or rf.stem.startswith(base.raw_stem + "-") or rf.stem.startswith(base.raw_stem + " "):
                matched_base = base
                variant_suffix = rf.stem[len(base.raw_stem) :].lstrip("_- ")
                break
        if matched_base is not None:
            _attach_variant(matched_base, rf, variant_suffix or "variant", cfg, budget)
        else:
            unpaired_rasters.append(rf)

    # 3. Group remaining standalone rasters (either exact stem prefix or common variant prefix like base_day / base_night)
    if unpaired_rasters:
        # First pass: check if any raster stem is a direct prefix of another (e.g. Crypt_10x8_140ppi + Crypt_10x8_140ppi_night)
        remaining = list(unpaired_rasters)
        remaining.sort(key=lambda p: (len(p.stem), p.name))
        raster_bases: list[ParsedMap] = []
        used: set[Path] = set()

        for rf in remaining:
            if rf in used:
                continue
            # Check if rf pairs to an existing raster base by exact prefix
            attached = False
            for rb in sorted(raster_bases, key=lambda m: len(m.raw_stem), reverse=True):
                if rf.stem.startswith(rb.raw_stem + "_") or rf.stem.startswith(rb.raw_stem + "-") or rf.stem.startswith(rb.raw_stem + " "):
                    suffix = rf.stem[len(rb.raw_stem) :].lstrip("_- ")
                    _attach_variant(rb, rf, suffix or "variant", cfg, budget)
                    used.add(rf)
                    attached = True
                    break
            if attached:
                continue

            # Check if rf shares a canonical variant prefix (e.g. base_day.png + base_night_mismatched.png)
            m_var = _VARIANT_SUFFIX_RE.match(rf.stem)
            if m_var:
                group_prefix = m_var.group(1)
                for rb in raster_bases:
                    m_rb = _VARIANT_SUFFIX_RE.match(rb.raw_stem)
                    if m_rb and m_rb.group(1).lower() == group_prefix.lower():
                        _attach_variant(rb, rf, m_var.group(2), cfg, budget)
                        used.add(rf)
                        attached = True
                        break
            if attached:
                continue

            pm = parse_raster_file(
                rf,
                grid_cols=cfg.grid_cols,
                grid_rows=cfg.grid_rows,
                ppi=cfg.ppi,
                max_input_bytes=cfg.max_input_bytes, budget=budget,
            )
            register_stem(pm)
            raster_bases.append(pm)
            parsed_maps.append(pm)
            used.add(rf)

    _check_output_name_collisions(parsed_maps)

    for pm in parsed_maps:
        global_warnings.extend(pm.warnings)

    return parsed_maps, global_warnings


def _check_output_name_collisions(parsed_maps: list[ParsedMap]) -> None:
    """Every output stem (base maps AND paired variants) must be unique
    case-insensitively. v1.0.0 silently overwrote e.g. Cave_night.png's outputs with Cave_night.jpg's,
    or a variant 'Cave night.png' with a second map 'Cave_night.dd2vtt', and listed both in the manifest.
    Case-insensitive because Windows/macOS file systems (and ZIP extraction there) fold case."""
    owners: dict[str, str] = {}

    def claim(stem: str, source: str) -> None:
        key = stem.lower()
        if key in owners and owners[key] != source:
            raise VTTPackError(
                ERR_NAME_COLLISION,
                f"Output name collision: {source!r} and {owners[key]!r} would both write outputs named {stem!r} "
                f"(names are compared case-insensitively for Windows/macOS). Rename one of the files.",
                EXIT_INPUT_ERROR,
                {"stem": stem, "first": owners[key], "second": source},
            )
        owners[key] = source

    for pm in parsed_maps:
        claim(pm.safe_stem, pm.source_path.name)
    for pm in parsed_maps:
        for v in pm.paired_variants:
            claim(f"{pm.safe_stem}_{v['variant_label']}", v["filename"])


def _attach_variant(base: ParsedMap, variant_path: Path, raw_suffix: str,
                    cfg: BuildConfig, budget: InputBudget) -> None:
    """Load, validate, and pair a sibling raster variant to its base map."""
    raw_bytes = read_input(variant_path, cfg.max_input_bytes, budget)
    img, img_fmt = _open_image_safe(raw_bytes, variant_path.name, budget)
    vw, vh = img.size
    safe_suffix, _ = sanitize_output_stem(raw_suffix, reject_traversal=True)

    if safe_suffix.casefold() == "base":
        raise VTTPackError(ERR_NAME_COLLISION, "The variant label 'base' is reserved. Rename the variant.")
    dim_ok = (vw == base.width_px and vh == base.height_px)
    if not dim_ok:
        msg = (
            f"Variant {variant_path.name} dimensions {vw}x{vh} do not match base map "
            f"{base.source_path.name} ({base.width_px}x{base.height_px})."
        )
        if cfg.strict:
            raise VTTPackError(
                ERR_VARIANT_GRID_MISMATCH,
                msg,
                EXIT_QA_GATE_FAILED,
                {"base": base.source_path.name, "variant": variant_path.name, "base_size": [base.width_px, base.height_px], "variant_size": [vw, vh]},
            )
        base.warnings.append(
            WarningEntry(
                WARN_VARIANT_GRID_MISMATCH,
                msg,
                source=variant_path.name,
                details={"base_size": [base.width_px, base.height_px], "variant_size": [vw, vh]},
            )
        )

    base.paired_variants.append(
        {
            "source_path": variant_path,
            "filename": variant_path.name,
            "variant_label": safe_suffix,
            "width_px": vw,
            "height_px": vh,
            "format": img_fmt,
            "byte_size": len(raw_bytes),
            "dimension_match": dim_ok,
            "image": img,
        }
    )


def inspect_path(input_path: Path, cfg: BuildConfig | None = None) -> dict[str, Any]:
    """Read-only QA inspection of input file/folder. Writes zero files."""
    conf = cfg or BuildConfig()
    parsed_maps, warnings = _discover_inputs(input_path, conf)
    if conf.strict and warnings:
        raise VTTPackError(ERR_STRICT_WARNINGS, "Inspection found QA warnings.", EXIT_QA_GATE_FAILED,
                           {"warnings": [w.to_dict() for w in warnings]})
    items = []
    for pm in parsed_maps:
        items.append(
            {
                "source_file": pm.source_path.name,
                "source_kind": pm.source_kind,
                "safe_stem": pm.safe_stem,
                "width_px": pm.width_px,
                "height_px": pm.height_px,
                "map_origin_sq": [pm.map_origin_x, pm.map_origin_y],
                "map_size_sq": [pm.map_size_x, pm.map_size_y],
                "pixels_per_grid": pm.pixels_per_grid,
                "source_image_format": pm.source_image_format,
                "source_file_bytes": pm.source_file_bytes,
                "raw_image_bytes": pm.raw_image_bytes,
                "geometry": pm.geometry.to_manifest_dict() if pm.geometry else None,
                "paired_variants": [
                    {
                        "filename": v["filename"],
                        "variant_label": v["variant_label"],
                        "width_px": v["width_px"],
                        "height_px": v["height_px"],
                        "dimension_match": v["dimension_match"],
                    }
                    for v in pm.paired_variants
                ],
                "warnings": [w.to_dict() for w in pm.warnings],
            }
        )
    return {
        "tool": "vttpack",
        "version": __version__,
        "mode": "inspect",
        "input_count": len(items),
        "warning_count": len(warnings),
        "maps": items,
        "warnings": [w.to_dict() for w in warnings],
    }


def _write_bytes_safe(stage_root: Path, rel_posix: str, data: bytes) -> Path:
    clean_rel = ensure_safe_zip_member_name(rel_posix)
    target = stage_root / Path(clean_rel)
    target.parent.mkdir(parents=True, exist_ok=True)
    resolved = ensure_within_root(stage_root, target, f"output file {clean_rel}")
    if resolved.exists() or any(p.name.lower() == resolved.name.lower() for p in resolved.parent.iterdir()):
        # Defensive (v1.0.1): never silently overwrite an artifact produced earlier in the same run.
        raise VTTPackError(
            ERR_NAME_COLLISION,
            f"Two outputs resolve to the same file name {clean_rel!r} (case-insensitive).",
            EXIT_INPUT_ERROR,
            {"rel_path": clean_rel},
        )
    if clean_rel in {CSV_MANIFEST, JSON_MANIFEST} and len(data) > MAX_MANIFEST_BYTES:
        raise VTTPackError(ERR_OUTPUT_TOO_LARGE, "Split this batch into smaller manifests.", EXIT_QA_GATE_FAILED)
    with resolved.open("xb") as handle:
        handle.write(data)
    return resolved


def _create_deterministic_zip(stage_root: Path, zip_rel_name: str, member_rel_paths: list[str]) -> tuple[Path, int, str]:
    """Create a deterministic, Zip-Slip-safe release ZIP archive inside stage_root."""
    clean_zip = ensure_safe_zip_member_name(zip_rel_name)
    zip_path = ensure_within_root(stage_root, stage_root / clean_zip, "release zip")
    with zipfile.ZipFile(zip_path, mode="x", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for rel in sorted(member_rel_paths):
            safe_rel = ensure_safe_zip_member_name(rel)
            src = ensure_within_root(stage_root, stage_root / safe_rel, "zip source")
            info = zipfile.ZipInfo(filename=safe_rel, date_time=DETERMINISTIC_ZIP_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = 0o644 << 16
            with src.open("rb") as reader, zf.open(info, "w") as writer:
                shutil.copyfileobj(reader, writer)
    return zip_path, zip_path.stat().st_size, file_digest(zip_path)


def _preflight(maps: list[ParsedMap], cfg: BuildConfig) -> None:
    """Never print a guessed grid or stretch a mismatched variant."""
    tiles = 0
    if set(cfg.targets) == {"uvtt_slim"} and any(pm.source_kind != "uvtt" for pm in maps):
        raise VTTPackError(ERR_INVALID_ARGS, "A raster source needs at least one raster or print target.")
    for pm in maps:
        if "roll20_marketplace" not in cfg.targets:
            pm.warnings = [w for w in pm.warnings if not w.code.startswith("WARN_ROLL20_MARKETPLACE_")]
        if any(not v["dimension_match"] for v in pm.paired_variants):
            raise VTTPackError(ERR_VARIANT_GRID_MISMATCH,
                               f"Fix the size of the variants paired with {pm.safe_stem}.", EXIT_QA_GATE_FAILED)
        for name, paper in (("print_letter", "letter"), ("print_a4", "a4")):
            if name not in cfg.targets:
                continue
            if any(w.code == WARN_GRID_ASSUMED for w in pm.warnings):
                raise VTTPackError(ERR_GRID_REQUIRED, "Printing requires a known grid. Pass --ppi or both grid dimensions.",
                                   EXIT_QA_GATE_FAILED)
            plan = compute_print_plan(pm.map_size_x, pm.map_size_y, paper,
                                      margin_in=cfg.margin_in, overlap_in=cfg.overlap_in)
            tiles += len(plan.tiles) * (1 + len(pm.paired_variants))
            if tiles > MAX_BATCH_TILES:
                raise VTTPackError(ERR_PRINT_PAGE_LIMIT, "Split this batch into fewer print tiles.", EXIT_QA_GATE_FAILED)


def build_release(input_path: Path, out_dir: Path, cfg: BuildConfig) -> dict[str, Any]:
    """Execute an offline batch build, writing only to a fresh destination."""
    check_new_directory(out_dir)
    if cfg.allow_dimension_mismatch:
        raise VTTPackError(ERR_INVALID_ARGS, "The dimension override is inspection-only.")
    if not cfg.targets or len(set(cfg.targets)) != len(cfg.targets):
        raise VTTPackError(ERR_INVALID_ARGS, "Choose one or more distinct targets.")
    if cfg.uvtt_max_bytes is not None and cfg.uvtt_max_bytes <= 0:
        raise VTTPackError(ERR_INVALID_ARGS, "--uvtt-max-bytes must be a positive number or 0 to disable.")
    if cfg.uvtt_image_format not in {"PNG", "JPEG", "WEBP"}:
        raise VTTPackError(ERR_INVALID_ARGS, "Unknown UVTT image format.")
    # Validate targets
    invalid_targets = [t for t in cfg.targets if t not in ALL_TARGETS]
    if invalid_targets:
        raise VTTPackError(
            ERR_INVALID_ARGS,
            f"Unknown target(s): {', '.join(invalid_targets)}. Valid targets: {', '.join(ALL_TARGETS)}",
            EXIT_INPUT_ERROR,
        )
    if "custom" in cfg.targets and (cfg.max_bytes is None or cfg.max_bytes <= 0):
        raise VTTPackError(
            ERR_INVALID_ARGS,
            "Target 'custom' requires --max-bytes to be a positive integer.",
            EXIT_INPUT_ERROR,
        )
    if cfg.max_bytes is not None and cfg.max_bytes <= 0:
        raise VTTPackError(ERR_INVALID_ARGS, "--max-bytes must be > 0.", EXIT_INPUT_ERROR)
    # v1.0.1: reject non-finite / out-of-range numeric options with a structured exit 2 (v1.0.0 crashed with exit 1)
    for val, name in ((cfg.margin_in, "--margin-in"), (cfg.overlap_in, "--overlap-in")):
        if not isinstance(val, (int, float)) or not math.isfinite(val):
            raise VTTPackError(ERR_INVALID_ARGS, f"{name} must be a finite number (got {val!r}).", EXIT_INPUT_ERROR)
    if not (0 <= int(cfg.webp_quality) <= 100):
        raise VTTPackError(ERR_INVALID_ARGS, f"--webp-quality must be 0..100 (got {cfg.webp_quality}).", EXIT_INPUT_ERROR)
    if not (1 <= int(cfg.uvtt_quality) <= 100):
        raise VTTPackError(ERR_INVALID_ARGS, f"--uvtt-quality must be 1..100 (got {cfg.uvtt_quality}).", EXIT_INPUT_ERROR)

    parsed_maps, _ = _discover_inputs(input_path, cfg)
    _preflight(parsed_maps, cfg)
    all_warnings = []

    artifacts: list[OutputArtifact] = []
    manifest_maps: list[dict[str, Any]] = []
    written_rel_paths: list[str] = []

    with output_staging(out_dir) as stage_root:
        artifact_bytes = 0

        def save_artifact(rel: str, data: bytes) -> None:
            nonlocal artifact_bytes
            artifact_bytes += len(data)
            if artifact_bytes > MAX_OUTPUT_BYTES:
                raise VTTPackError(ERR_OUTPUT_TOO_LARGE, "Split this batch; artifacts exceed 512 MiB.",
                                   EXIT_QA_GATE_FAILED)
            _write_bytes_safe(stage_root, rel, data)
            written_rel_paths.append(rel)

        for pm in parsed_maps:
            map_warnings = list(pm.warnings)
            map_artifacts: list[OutputArtifact] = []

            # Build list of (variant_label, image_obj, src_filename, dim_match)
            raster_entries: list[tuple[str, Image.Image, str, bool]] = [
                ("base", pm.image, pm.source_path.name, True)
            ]
            for v in pm.paired_variants:
                raster_entries.append((v["variant_label"], v["image"], v["filename"], v["dimension_match"]))

            grid_tag = _format_grid_tag(pm.map_size_x, pm.map_size_y, pm.pixels_per_grid)

            # 1. Slim Repacked UVTT (for UVTT base maps and dimension-matched paired variants)
            if "uvtt_slim" in cfg.targets and pm.source_kind == "uvtt" and pm.uvtt_payload is not None:
                for var_label, var_img, var_src, dim_ok in raster_entries:
                    if var_label != "base" and not dim_ok:
                        continue  # Never attach walls to a dimension-mismatched variant
                    slim_bytes, slim_q, embedded_len = build_slim_uvtt_bytes(
                        pm.uvtt_payload,
                        var_img,
                        image_format=cfg.uvtt_image_format,
                        default_quality=cfg.uvtt_quality,
                        max_total_bytes=cfg.uvtt_max_bytes,
                        prune_degenerate_walls=cfg.prune_degenerate_walls,
                        exact_scan=cfg.exact_quality_scan,
                        source_label=var_src,
                    )
                    suffix_part = "" if var_label == "base" else f"_{var_label}"
                    rel = f"uvtt_slim/{pm.safe_stem}{suffix_part}.dd2vtt"
                    save_artifact(rel, slim_bytes)
                    art = OutputArtifact(
                        map_stem=pm.safe_stem,
                        variant_label=var_label,
                        target="uvtt_slim",
                        rel_path=rel,
                        format_name=f"UVTT({cfg.uvtt_image_format.upper()})",
                        byte_size=len(slim_bytes),
                        cap_bytes=cfg.uvtt_max_bytes,
                        quality=slim_q,
                        width_px=var_img.size[0],
                        height_px=var_img.size[1],
                        final_ppi=pm.pixels_per_grid,
                        downscaled=False,
                        page_count=None,
                        status="PASS",
                        sha256=_sha256_bytes(slim_bytes),
                        extra={
                            "source_uvtt_bytes": pm.source_file_bytes,
                            "embedded_image_bytes": embedded_len,
                            "compression_ratio": round(len(slim_bytes) / max(1, pm.source_file_bytes), 4),
                            "inherited_walls_from_base": var_label != "base",
                        },
                    )
                    map_artifacts.append(art)

            # 2. Optimized standalone WebP
            if "vtt_webp" in cfg.targets:
                for var_label, var_img, var_src, dim_ok in raster_entries:
                    webp_bytes = encode_image_bytes(var_img, "WEBP", cfg.webp_quality)
                    suffix_part = "" if var_label == "base" else f"_{var_label}"
                    tag_part = f"_{grid_tag}" if cfg.tag_grid_in_name else ""
                    rel = f"vtt_webp/{pm.safe_stem}{suffix_part}{tag_part}.webp"
                    save_artifact(rel, webp_bytes)
                    map_artifacts.append(
                        OutputArtifact(
                            map_stem=pm.safe_stem,
                            variant_label=var_label,
                            target="vtt_webp",
                            rel_path=rel,
                            format_name="WEBP",
                            byte_size=len(webp_bytes),
                            cap_bytes=None,
                            quality=cfg.webp_quality,
                            width_px=var_img.size[0],
                            height_px=var_img.size[1],
                            final_ppi=pm.pixels_per_grid,
                            downscaled=False,
                            page_count=None,
                            status="PASS" if dim_ok else "WARN",
                            sha256=_sha256_bytes(webp_bytes),
                        )
                    )

            # 3. Roll20 & Custom Byte-Budgeted Profiles
            for target_name in cfg.targets:
                if target_name == "roll20_marketplace":
                    cap, fmt = ROLL20_PROFILES[target_name], "JPEG"
                elif target_name in ROLL20_PROFILES or target_name == "custom":
                    cap = cfg.max_bytes or ROLL20_PROFILES[target_name]
                    fmt = "WEBP" if cfg.roll20_webp else "JPEG"
                else:
                    continue

                for var_label, var_img, var_src, dim_ok in raster_entries:
                    res = export_budgeted_image(
                        var_img,
                        map_size_x=pm.map_size_x,
                        map_size_y=pm.map_size_y,
                        source_ppi=pm.pixels_per_grid,
                        cap_bytes=cap,
                        fmt=fmt,
                        allow_downscale=cfg.allow_downscale,
                        exact_scan=cfg.exact_quality_scan,
                        source_label=var_src,
                        warnings_out=map_warnings,
                        ppi_ladder=MARKETPLACE_PPI_LADDER if target_name == "roll20_marketplace" else DOWNSCALE_PPI_LADDER,
                    )
                    suffix_part = "" if var_label == "base" else f"_{var_label}"
                    final_tag = _format_grid_tag(pm.map_size_x, pm.map_size_y, res.final_ppi)
                    tag_part = f"_{final_tag}" if cfg.tag_grid_in_name else ""
                    rel = f"{target_name}/{pm.safe_stem}{suffix_part}{tag_part}{res.ext}"
                    save_artifact(rel, res.data)
                    map_artifacts.append(
                        OutputArtifact(
                            map_stem=pm.safe_stem,
                            variant_label=var_label,
                            target=target_name,
                            rel_path=rel,
                            format_name=res.format_name,
                            byte_size=res.byte_size,
                            cap_bytes=res.cap_bytes,
                            quality=res.quality,
                            width_px=res.width_px,
                            height_px=res.height_px,
                            final_ppi=res.final_ppi,
                            downscaled=res.downscaled,
                            page_count=None,
                            status="PASS" if (dim_ok and not res.downscaled) else "WARN",
                            sha256=_sha256_bytes(res.data),
                            extra={"probes_evaluated": res.probes_evaluated},
                        )
                    )

            # 4. Calibrated 1-Inch Tiled Print PDFs (US Letter & A4)
            for print_target, paper in (("print_letter", "letter"), ("print_a4", "a4")):
                if print_target not in cfg.targets:
                    continue
                for var_label, var_img, var_src, dim_ok in raster_entries:
                    suffix_part = "" if var_label == "base" else f"_{var_label}"
                    title = f"{pm.safe_stem}{suffix_part}"
                    pdf_bytes, plan, total_pages = generate_tiled_print_pdf(
                        var_img,
                        map_title=title,
                        map_size_x_sq=pm.map_size_x,
                        map_size_y_sq=pm.map_size_y,
                        paper=paper,
                        margin_in=cfg.margin_in,
                        overlap_in=cfg.overlap_in,
                        include_index=cfg.include_index,
                    )
                    rel = f"{print_target}/{title}_{paper}_1in_tiled.pdf"
                    save_artifact(rel, pdf_bytes)
                    map_artifacts.append(
                        OutputArtifact(
                            map_stem=pm.safe_stem,
                            variant_label=var_label,
                            target=print_target,
                            rel_path=rel,
                            format_name="PDF-1.7",
                            byte_size=len(pdf_bytes),
                            cap_bytes=None,
                            quality=90,
                            width_px=var_img.size[0],
                            height_px=var_img.size[1],
                            final_ppi=pm.pixels_per_grid,
                            downscaled=False,
                            page_count=total_pages,
                            status="PASS" if dim_ok else "WARN",
                            sha256=_sha256_bytes(pdf_bytes),
                            extra={
                                "print_plan": plan.to_dict(),
                                "include_index": cfg.include_index,
                            },
                        )
                    )

            artifacts.extend(map_artifacts)
            all_warnings.extend(map_warnings)

            manifest_maps.append(
                {
                    "source_file": pm.source_path.name,
                    "source_kind": pm.source_kind,
                    "safe_stem": pm.safe_stem,
                    "width_px": pm.width_px,
                    "height_px": pm.height_px,
                    "map_origin_sq": [pm.map_origin_x, pm.map_origin_y],
                    "map_size_sq": [pm.map_size_x, pm.map_size_y],
                    "pixels_per_grid": pm.pixels_per_grid,
                    "source_file_bytes": pm.source_file_bytes,
                    "raw_image_bytes": pm.raw_image_bytes,
                    "geometry": pm.geometry.to_manifest_dict() if pm.geometry else None,
                    "paired_variants": [
                        {
                            "filename": v["filename"],
                            "variant_label": v["variant_label"],
                            "width_px": v["width_px"],
                            "height_px": v["height_px"],
                            "dimension_match": v["dimension_match"],
                        }
                        for v in pm.paired_variants
                    ],
                    "warnings": [w.to_dict() for w in map_warnings],
                    "artifact_count": len(map_artifacts),
                }
            )

        # Deduplicate warnings deterministically
        dedup_warnings: list[dict[str, Any]] = []
        seen_w: set[str] = set()
        for w in all_warnings:
            wd = w.to_dict()
            key = json.dumps(wd, sort_keys=True)
            if key not in seen_w:
                seen_w.add(key)
                dedup_warnings.append(wd)

        if cfg.strict and dedup_warnings:
            raise VTTPackError(
                ERR_STRICT_WARNINGS,
                f"Strict mode failed: {len(dedup_warnings)} QA warning(s) emitted ({', '.join(sorted({w['code'] for w in dedup_warnings}))}).",
                EXIT_QA_GATE_FAILED,
                {"warnings": dedup_warnings},
            )

        manifest: dict[str, Any] = {
            "tool": "vttpack",
            "version": __version__,
            "schema_version": "1.1",
            "status": "WARN" if dedup_warnings else "PASS",
            "targets": list(cfg.targets),
            "map_count": len(manifest_maps),
            "artifact_count": len(artifacts),
            "warning_count": len(dedup_warnings),
            "maps": manifest_maps,
            "artifacts": [a.to_dict() for a in artifacts],
            "warnings": dedup_warnings,
        }

        manifest_json_bytes = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")
        _write_bytes_safe(stage_root, "release_manifest.json", manifest_json_bytes)
        written_rel_paths.append("release_manifest.json")

        # Write creator-friendly CSV manifest
        csv_buf = io.StringIO()
        writer = csv.writer(csv_buf, lineterminator="\n")
        writer.writerow(
            [
                "map_stem",
                "variant",
                "target",
                "rel_path",
                "format",
                "byte_size",
                "cap_bytes",
                "quality",
                "width_px",
                "height_px",
                "final_ppi",
                "downscaled",
                "page_count",
                "status",
                "sha256",
            ]
        )
        for a in artifacts:
            writer.writerow(
                [
                    a.map_stem,
                    a.variant_label,
                    a.target,
                    a.rel_path,
                    a.format_name,
                    a.byte_size,
                    "" if a.cap_bytes is None else a.cap_bytes,
                    "" if a.quality is None else a.quality,
                    "" if a.width_px is None else a.width_px,
                    "" if a.height_px is None else a.height_px,
                    "" if a.final_ppi is None else a.final_ppi,
                    "true" if a.downscaled else "false",
                    "" if a.page_count is None else a.page_count,
                    a.status,
                    a.sha256,
                ]
            )
        csv_bytes = csv_buf.getvalue().encode("utf-8")
        _write_bytes_safe(stage_root, "release_manifest.csv", csv_bytes)
        written_rel_paths.append("release_manifest.csv")

        digests = {a.rel_path: a.sha256 for a in artifacts}
        digests[JSON_MANIFEST] = _sha256_bytes(manifest_json_bytes)
        digests[CSV_MANIFEST] = _sha256_bytes(csv_bytes)
        _write_bytes_safe(stage_root, CHECKSUMS, checksum_text(digests))
        written_rel_paths.append(CHECKSUMS)

        zip_info: dict[str, Any] | None = None
        if cfg.create_zip:
            # v1.0.1: resolve() so "vttpack build . --zip" names the ZIP after the folder (v1.0.0 failed: empty stem)
            folder_name = input_path.resolve().name or "vttpack_pack"
            pack_stem, _ = sanitize_output_stem(
                parsed_maps[0].safe_stem if len(parsed_maps) == 1 else folder_name,
                reject_traversal=True,
            )
            zip_name = f"{pack_stem}_release.zip"
            _, zsize, zsha = _create_deterministic_zip(stage_root, zip_name, written_rel_paths)
            _write_bytes_safe(stage_root, zip_name + ".sha256", checksum_text({zip_name: zsha}))
            zip_info = {"filename": zip_name, "byte_size": zsize, "sha256": zsha, "member_count": len(set(written_rel_paths))}

        manifest["release_zip"] = zip_info
        # Read the staged bytes back through the same verifier users call.
        # An inconsistent pack must never reach the publishing step.
        verify_release(stage_root)

    return manifest
