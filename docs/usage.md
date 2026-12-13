# Choosing a release

## 1. Inspect the input

`vttpack inspect PATH` prints JSON without generating a release. Give it
one file to process just that file. Give it a directory to match variants;
there is no recursion. Hidden entries are skipped. Put only the intended maps
in the folder.

- **UVTT:** `.dd2vtt`, `.uvtt` or `.df2vtt`, UTF-8 JSON with
  `resolution.map_size.x/y`, `resolution.pixels_per_grid` and a base64
  `image` containing a still PNG, JPEG or WebP. An omitted origin defaults to
  (0,0). QA converts points using `(point − origin) × pixels_per_grid`.
  Source dimensions must agree with the rounded header within one pixel on
  each axis. Inspection alone permits `--allow-dimension-mismatch`.
- **Variants:** `Port_night.png`, `Port-rain.jpg` or `Port snow.webp`
  pair with `Port.dd2vtt`. Longest matching UVTT stem wins, case-sensitive.
  Other rasters can pair by a common prefix or recognizable endings such as
  `_day`/`_night`. Exact dimensions are mandatory for builds. A same-size
  image with shifted objects still needs your judgment. Use separate folders
  to keep unrelated maps apart. The suffix `base` is reserved.
- **Standalone images:** PNG, JPEG and WebP. Specify `--ppi 100` (pixels
  per grid square, not printer DPI) or both `--grid-cols` and `--grid-rows`.
  Explicit settings supersede filename inference and apply across standalone
  maps. A filename like `Port_20x15_140ppi.png` works. Size-only tags implying
  less than 10 pixels per square are ignored to avoid interpreting a pixel size
  as a grid. A guessed grid emits `WARN_GRID_ASSUMED`. It cannot be printed.
- Raster input should already be upright. Editing metadata, color profiles,
  EXIF-dependent orientation and animation are not preserved. Print composites
  transparency on white; virtual JPEGs composite on black. Prefer PNG for
  transparent artwork or sharp line art inside UVTT.

`--strict` rejects all warnings from the chosen operation. Inspection includes
general marketplace advisories; a build only applies those advisories if the
marketplace target is selected. An advisory is not a gate unless strict mode
is on. QA counts exclude malformed portals and zero-length segments, but by
default those original UVTT fields still travel in the file.

## 2. Choose outputs

Pass a comma-separated `--targets` list. The first five rows are the defaults.

| Target | Result | Budget or scale |
|---|---|---|
| `uvtt_slim` | Repacked UVTT, only for UVTT sources and matched variants | 19,000,000 bytes total by default |
| `vtt_webp` | Standalone WebP | quality 85, no byte target |
| `roll20_web_fast` | JPEG | 5,000,000 bytes |
| `print_letter` | US Letter PDF | 8.5 × 11 in sheets |
| `print_a4` | A4 PDF | 210 × 297 mm sheets |
| `custom` | JPEG | requires `--max-bytes` |
| `roll20_marketplace` | JPEG only | 10,000,000 bytes |
| `roll20_free`, `roll20_plus`, `roll20_pro` | JPEG | 19, 48 or 95 million bytes |

These are **local presets**, not verified service limits. No login, upload or
native import takes place. The marketplace preset does not make nonconforming
source dimensions compliant. Check your chosen destination separately.

- `--max-bytes` overrides the budgeted raster presets except marketplace.
  `--roll20-webp` switches those same outputs to WebP. `--webp-quality`
  controls `vtt_webp` only.
- `--uvtt-max-bytes` separately bounds the whole compact JSON, including
  image encoding overhead. Zero disables that cap. `--uvtt-image-format`
  accepts `WEBP` (default), `PNG` or `JPEG`. For lossy codecs the maximum is
  `--uvtt-quality`, default 85. The name `slim` does not promise every input
  gets smaller. The sample uses PNG because its flat colors compress well.
- By default the quality search checks the upper bound, brackets a suitable
  integer, and probes a neighborhood. It may miss the highest passing
  quality. `--exact-quality-scan` descends to the highest fit in 55–92
  for budgeted rasters, or from the requested UVTT quality down to 55
  (a request below 55 tests only that quality). If nothing fits, the
  command fails instead of emitting an over-budget asset.
- `--allow-downscale` permits lowering resolution only for budgeted rasters.
  It tries lower values from 140, 100 and 70 px/square, with a fallback
  step toward 35 for already small grids. Marketplace uses 140 and 70
  only and filters downscaled dimensions to multiples of 70. Check final
  dimensions and rounding for fractional grids. A downscale is a warning.
- `--prune-degenerate-walls` removes consecutive duplicate wall coordinates
  and short wall polylines in the repacked map. It does not repair portals,
  validate every vendor extension or remove unknown fields. Parsed non-image
  values normally survive; JSON whitespace, key order and numeric spelling
  do not. No native scene or proprietary project is created.
- `--include-index` prepends the overview and calibration sheet.
  `--margin-in` defaults to 0.5 (0–2 allowed), `--overlap-in` to 0.25
  (0–1 allowed). Margins below one third of an inch omit page labels and
  check bars. Below 14 points, crop ticks are omitted too. Use the default
  unless you know your printer's limits. A narrow tile can be too small for
  a label on the overview; the guide then names or counts these omissions.
  Actual pages still follow in row order. Overlap alignment ticks, when
  present, stay outside the map. Trim the border, align repeated art and tape.

## 3. Check and deliver

`--out` must be **absent**, with its parent already present. A release is
staged and verified in a sibling folder. After QA, the tool claims the directory
exclusively and hard-links each file without replacing existing names.
`release_manifest.json` is published last. This is not a transaction across
power loss. After an interruption use a fresh folder, check its contents,
and decide manually what to do with any abandoned staging files.

`release_manifest.json` (schema 1.1) lists source names, QA, print coordinates
and artifact sizes, hashes, budgets and settings. `release_manifest.csv` is a
flat artifact index. `release.sha256` covers both manifests and the listed
artifacts. `--zip` adds an archive containing those files and a separate
`.zip.sha256` next to the archive. The console's `--json-log` summary includes
the resulting ZIP hash; the on-disk manifest cannot include the hash of an
archive containing itself.

`vttpack verify DIRECTORY` checks the known inventory, sizes, caps, both manifest
digests and all listed file digests. It checks the external ZIP digest if the
archive or its sidecar is present, without parsing or extracting that ZIP.
A folder extracted from the pack normally has neither. Extra non-archive files
are ignored. Verification does not validate the semantic contents of the
CSV, authenticate the checksum source, or certify the files for import.
To share only the pack, retain a trusted copy of the ZIP digest independently.

| Exit | Meaning | Next step |
|---|---|---|
| 0 | Success, possibly warnings | Read the report before distribution |
| 1 | Local I/O or runtime problem | Check codecs, free space, permissions and hard-link support |
| 2 | Invalid inputs, options or output conflict | Fix the input or pick another output directory |
| 3 | QA, budget, print or integrity failure | Inspect the reported mismatch before retrying |

Run `vttpack build --help` for all flags. A successful check is not proof
that a player application supports the chosen file or that a printer uses
the requested physical scale.
