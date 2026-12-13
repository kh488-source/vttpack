# Reproducing the reference run

The sample in [the README](../README.md) uses a 9 × 6 grid, 140 pixels
per square and an origin of (2.5, −1.25) squares. The 1,260 × 840 day and
dusk maps share the same geometry. Both are made by
[the fixture generator](../examples/tidegate.py). No account is needed.

## Run the checks

From the repository root, using an environment with Pillow 13:

```sh
python -m unittest discover -s tests -v
python examples/tidegate.py regenerated
python -m vttpack inspect regenerated --strict
python -m vttpack build examples/maps --out demo --include-index --strict --zip \
  --uvtt-image-format PNG --max-bytes 120000 --exact-quality-scan
python -m vttpack verify demo
python tools/measure.py demo
```

The generator and builder require new folder names. Rendering uses the
external Poppler `pdftoppm` utility; two tests skip explicitly without it.
`tools/measure.py` requires it and can additionally use an installed
`pypdf` for strict parsing. The measurement tool does not import VTTPack
or use the generated tile plan as its measurement reference. Run it on
a trusted, freshly generated Tidegate demo with the exact options above.

For the complete Linux wheel check:

```sh
python tools/offline_check.py
```

This optional check expects a Linux CPython environment with `venv`, a
recent pip supporting `--python`, setuptools ≥77 and an existing Pillow
13 distribution with JPEG, PNG and WebP. It stages a source copy, builds
without package indexes, creates a temporary environment without shared
site packages, links the installed Pillow distribution and codecs, then
installs **only** the newly built VTTPack wheel using `--no-deps`. It
runs the suite against that installation, compares console and module
ZIPs, tries an existing destination, verifies the original, uninstalls
the temporary wheel and deletes its own temporary directory. It is not
a test of obtaining Pillow on a clean machine or a network-isolation audit.

## Reference measurements

Linux x86-64, CPython 3.12.16, Pillow 13.0.0, pip 26.2.2, setuptools
84.2.1, Poppler 26.05.0, pypdf 6.21.4. The measurements describe one
build, not platform limits or performance guarantees.

| Observation | Day | Dusk |
|---|---:|---:|
| Whole PNG-in-UVTT file | 30,302 B | 30,314 B |
| Standalone WebP | 60,340 B | 48,878 B |
| JPEG before cap, q92 | 189,189 B | 156,814 B |
| Highest JPEG q at ≤120,000 B | 73 | 83 |
| Final JPEG size | 117,593 B | 118,315 B |
| Letter / A4 pages including guide | 3 / 3 | 3 / 3 |

The JPEG comparator independently tried all 38 integer qualities from
55 through 92 for each variant. Both PNG repacks matched their original
pixels and all parsed non-image fields. Origin-adjusted light centers
were (455,315) and (805,525) pixels. The first wall ran from (385,350)
to (385,70) pixels.

The four guide sheets rendered at 300 dpi measured **300 × 300 px** for
the one-inch square, **900 px** for the three-inch rule and **590 px**
for the 50 mm rule (ideal: 590.55 px). The eight tile check bars measured
144 px at 144 dpi. The comparison sampled 228 tile colors at calculated
positions. The test suite also uses seven independent print geometries
on both paper types, including zero margins and fractional square counts.
These are software renders, not measurements from paper.

All 13 ZIP members matched their respective loose files. The reference
ZIP was 1,304,546 bytes. Its SHA-256 on the tested build was
`de442cde78fd06a7bb0591d7882d474086f2e6ccc6439f37f156baa84b2fb023`.
Fixed ZIP/PDF metadata dates are reproducibility constants, not release
dates. Other Python, decoder, compression or encoder builds may produce
different bytes. Compare the geometry and measured limits before treating
a changed digest across builds as a defect.
