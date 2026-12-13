"""Command-line interface for VTTPack."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from . import __version__
from .errors import EXIT_OK, EXIT_RUNTIME_ERROR, VTTPackError
from .verify import verify_release
from .pipeline import ALL_TARGETS, DEFAULT_TARGETS, BuildConfig, build_release, inspect_path


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vttpack",
        description="Inspect local maps, package variants and 1-inch print tiles, or check a release folder.",
    )
    parser.add_argument("--version", action="version", version=f"vttpack {__version__}")

    sub = parser.add_subparsers(dest="command", required=True)

    p_verify = sub.add_parser("verify", help="Check the manifests, listed artifacts and optional ZIP by SHA-256.")
    p_verify.add_argument("directory", help="Built or extracted release folder.")

    # inspect subcommand
    p_ins = sub.add_parser("inspect", help="Read-only QA inspection of a map file or folder (writes zero files).")
    p_ins.add_argument("input_path", help="Path to a .dd2vtt/.uvtt/.df2vtt, raster image, or folder of map files.")
    p_ins.add_argument("--allow-dimension-mismatch", action="store_true", help="Warn instead of failing on header/image dimension mismatch.")
    p_ins.add_argument("--grid-cols", type=float, default=None, help="Explicit grid columns for standalone raster inputs.")
    p_ins.add_argument("--grid-rows", type=float, default=None, help="Explicit grid rows for standalone raster inputs.")
    p_ins.add_argument("--ppi", type=float, default=None, help="Explicit pixels per grid square for standalone raster inputs.")
    p_ins.add_argument("--strict", action="store_true", help="Fail with exit code 3 on any inspection warning.")

    # build subcommand
    p_bld = sub.add_parser("build", help="Write map variants, print tiles, manifests and checksums.")
    p_bld.add_argument("input_path", help="Path to a .dd2vtt/.uvtt/.df2vtt, raster image, or folder of map files.")
    p_bld.add_argument("--out", required=True, help="New folder name under an existing local directory. Existing destinations are refused.")
    p_bld.add_argument(
        "--targets",
        default=",".join(DEFAULT_TARGETS),
        help=f"Comma-separated targets from: {', '.join(ALL_TARGETS)}. Default: {','.join(DEFAULT_TARGETS)}",
    )
    p_bld.add_argument("--margin-in", type=float, default=0.5, help="Print margin, 0 to 2 inches (default: 0.5).")
    p_bld.add_argument("--overlap-in", type=float, default=0.25, help="Print overlap, 0 to 1 inch (default: 0.25).")
    p_bld.add_argument("--include-index", action="store_true", help="Add Page 1 Assembly Overview + Calibration Test Sheet to Print PDFs.")
    p_bld.add_argument("--allow-downscale", action="store_true", help="Try lower pixels per square if a raster exceeds its cap even at low quality.")
    p_bld.add_argument("--roll20-webp", action="store_true", help="Encode Roll20 non-Marketplace profiles as WebP (Marketplace stays strict JPG).")
    p_bld.add_argument("--max-bytes", type=int, default=None, help="Custom byte cap for 'custom' target or Roll20 non-Marketplace override.")
    p_bld.add_argument("--uvtt-image-format", choices=["WEBP", "JPEG", "PNG"], default="WEBP", help="Embedded image codec for uvtt_slim (default: WEBP).")
    p_bld.add_argument("--uvtt-quality", type=int, default=85, help="Max quality for uvtt_slim lossy repacking (default: 85).")
    p_bld.add_argument("--uvtt-max-bytes", type=int, default=19_000_000, help="Max total .dd2vtt file size for uvtt_slim (default: 19000000; 0 disables).")
    p_bld.add_argument("--webp-quality", type=int, default=85, help="WebP quality for vtt_webp export (default: 85).")
    p_bld.add_argument("--prune-degenerate-walls", action="store_true", help="Remove consecutive duplicate wall points and short polylines from uvtt_slim.")
    p_bld.add_argument("--no-grid-tag", action="store_true", help="Omit _<W>x<H>_<ppi>px suffix from raster output filenames.")
    p_bld.add_argument("--exact-quality-scan", action="store_true", help="Use exhaustive downward quality scan instead of bracketed search.")
    p_bld.add_argument("--grid-cols", type=float, default=None, help="Explicit grid columns for standalone raster inputs.")
    p_bld.add_argument("--grid-rows", type=float, default=None, help="Explicit grid rows for standalone raster inputs.")
    p_bld.add_argument("--ppi", type=float, default=None, help="Explicit pixels per grid square for standalone raster inputs.")
    p_bld.add_argument("--map-name", default=None, help="Optional single-file map name override (validated for path safety).")
    p_bld.add_argument("--strict", action="store_true", help="Fail with exit code 3 if any QA warnings are emitted.")
    p_bld.add_argument("--zip", dest="create_zip", action="store_true", help="Emit deterministic <pack>_release.zip archive.")
    p_bld.add_argument("--json-log", action="store_true", help="Emit machine-readable JSON diagnostics to stdout/stderr.")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    json_log = getattr(args, "json_log", False)

    try:
        if args.command == "verify":
            print(json.dumps(verify_release(Path(args.directory)), indent=2, sort_keys=True))
            return EXIT_OK

        if args.command == "inspect":
            cfg = BuildConfig(
                allow_dimension_mismatch=args.allow_dimension_mismatch,
                grid_cols=args.grid_cols,
                grid_rows=args.grid_rows,
                ppi=args.ppi,
                strict=args.strict,
            )
            report = inspect_path(Path(args.input_path), cfg)
            print(json.dumps(report, indent=2, sort_keys=True))
            return EXIT_OK

        if args.command == "build":
            targets = tuple(t.strip() for t in args.targets.split(",") if t.strip())
            uvtt_cap = None if args.uvtt_max_bytes == 0 else args.uvtt_max_bytes
            cfg = BuildConfig(
                targets=targets,
                margin_in=args.margin_in,
                overlap_in=args.overlap_in,
                include_index=args.include_index,
                allow_downscale=args.allow_downscale,
                roll20_webp=args.roll20_webp,
                max_bytes=args.max_bytes,
                uvtt_image_format=args.uvtt_image_format,
                uvtt_quality=args.uvtt_quality,
                uvtt_max_bytes=uvtt_cap,
                webp_quality=args.webp_quality,
                prune_degenerate_walls=args.prune_degenerate_walls,
                tag_grid_in_name=not args.no_grid_tag,
                exact_quality_scan=args.exact_quality_scan,
                strict=args.strict,
                create_zip=args.create_zip,
                grid_cols=args.grid_cols,
                grid_rows=args.grid_rows,
                ppi=args.ppi,
                map_name_override=args.map_name,
            )
            manifest = build_release(Path(args.input_path), Path(args.out), cfg)
            if json_log:
                print(json.dumps(manifest, indent=2, sort_keys=True))
            else:
                print(
                    f"VTTPack {__version__} [{manifest['status']}]: "
                    f"{manifest['map_count']} map(s), {manifest['artifact_count']} artifact(s), "
                    f"{manifest['warning_count']} warning(s) -> {Path(args.out).resolve()}"
                )
                for w in manifest["warnings"]:
                    print(f"  WARN [{w['code']}]: {w['message']}")
                if manifest.get("release_zip"):
                    rz = manifest["release_zip"]
                    print(f"  ZIP: {rz['filename']} ({rz['byte_size']:,} bytes, SHA-256: {rz['sha256'][:16]}...)")
            return EXIT_OK

        return EXIT_RUNTIME_ERROR
    except VTTPackError as exc:
        if json_log or args.command in {"inspect", "verify"}:
            print(json.dumps(exc.to_dict(), indent=2, sort_keys=True), file=sys.stderr)
        else:
            print(f"ERROR [{exc.code}]: {exc.message}", file=sys.stderr)
        return exc.exit_code
    except OSError as exc:
        err = {"status": "error", "error_code": "ERR_LOCAL_IO", "exit_code": EXIT_RUNTIME_ERROR,
               "message": f"Local I/O failed: {exc.strerror or 'check free space, permissions and hard-link support'}."}
        print(json.dumps(err), file=sys.stderr)
        return EXIT_RUNTIME_ERROR
    except Exception as exc:  # unexpected implementation or decoder failures
        err = {"status": "error", "error_code": "ERR_UNEXPECTED_RUNTIME", "exit_code": EXIT_RUNTIME_ERROR, "message": str(exc)}
        if json_log:
            print(json.dumps(err, indent=2), file=sys.stderr)
        else:
            print(f"ERROR [ERR_UNEXPECTED_RUNTIME]: {exc}", file=sys.stderr)
        return EXIT_RUNTIME_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
