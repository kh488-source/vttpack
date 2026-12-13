# VTTPack

Prepare one map for a virtual tabletop and a physical table. Start with a UVTT
export and a dusk image of the same scene. Keep the walls, doors and lights,
put a hard byte limit on the JPEGs, and print one inch per grid square on Letter
or A4 paper. Check the finished folder before handing it off.

**Release candidate.** [MIT License](LICENSE.txt). See the [notices](NOTICE.md)
for the source history, external tools and sample provenance.

## Try the included map

From the checkout root, with Python 3.12 and Pillow 13 already available:

```sh
python -m vttpack inspect examples/maps
python -m vttpack build examples/maps --out demo --include-index --strict --zip \
  --uvtt-image-format PNG --max-bytes 120000 --exact-quality-scan
python -m vttpack verify demo
```

Use a new output name on each run. A successful check reports **10 artifacts,
two manifests and one ZIP**. The labeled assembly sheet below is page one of
`demo/print_letter/Tidegate_letter_1in_tiled.pdf`, not a screen mockup.

[![Tidegate assembly sheet: two overlapping tiles and a one-inch calibration square](docs/tidegate.png)](docs/tidegate.png)

The sample is a 9 × 6 grid at 140 px per square. Inspection should find ten
wall segments, two rail segments, two doors, two lamps and a matching dusk
variant. On the [reference build](docs/verification.md), the day JPEG went
from 189,189 bytes at quality 92 to 117,593 bytes at quality 73. The dusk JPEG
fit at quality 83. Neither was resized.

**Print page one only** at 100% or Actual Size. Measure the square between
line centers before printing the remaining tiles. Disable Fit or Shrink.
The PNG preview is not a print master.

## Install or remove

The source commands above need no package installation. For a `vttpack`
console command, install from this checkout in a dedicated environment:

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install .
vttpack --version
# To remove the CLI later:
python -m pip uninstall vttpack
```

Normal installation may download Pillow and build tools. In a prepared
environment with Pillow 13, pip and setuptools ≥77, use
`python -m pip install --no-index --no-build-isolation --no-deps .` instead.
The CLI processes files locally. Use a Pillow build with JPEG, PNG and WebP
support. The exercised configuration is Linux x86-64, CPython 3.12.16,
Pillow 13.0.0, on a local filesystem supporting hard links.

## Use your own files

```sh
# Existing UVTT and equal-size variants in the same directory:
vttpack inspect ./maps
vttpack build ./maps --out pack-01 --include-index --zip

# A raster with 100 pixels per square: cap the JPEG and make a Letter PDF.
vttpack build Harbor.png --ppi 100 --targets custom,print_letter \
  --max-bytes 2000000 --include-index --out harbor-01
vttpack verify harbor-01
```

Choose a trusted, dedicated input directory. Review the pairing list first:
equal dimensions do not prove two paintings line up. The manifest names the
source files and the repacked UVTT retains non-image metadata. **Inspect
that information and your artwork rights before sharing anything.**

This is a packager, not a platform importer, hosted uploader or map editor.
No live VTT, Windows, macOS, desktop GUI or physical printer is certified.
Checksums detect changed bytes, not malicious authorship.

[Targets and limits](docs/usage.md) · [Run the checks](docs/verification.md) ·
[Changes](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) ·
[Security](SECURITY.md) · [Notices](NOTICE.md)
