# Source and third-party notices

SPDX-License-Identifier: MIT

Copyright (c) 2026 Margin Works. See [LICENSE.txt](LICENSE.txt).

## Components

- **VTTPack** descends from the prior 1.0.1 CLI and Python core. This revision adds
  bounded validation, fresh-folder output, checksum verification, print changes,
  new tests and a new sample. Development, testing, copy and sample generation
  were AI-assisted. No claim of wholly human authorship is made.
- **Tidegate** is a test pattern drawn from the points in [examples/tidegate.py](examples/tidegate.py).
  Its inputs and guide preview use no purchased map, third-party game content, map tiles or logos.
- **Pillow** supplies image I/O. The tested 13.0.0 distribution declares MIT-CMU;
  it and the codecs in its own distribution are external, not shipped here.
  Inspect the license files of the Pillow build you actually use.
- **Python** is external. Build and verification tools (pip and setuptools, MIT;
  optional pypdf, BSD-3-Clause; external Poppler utilities, GPL family) are not included.
  No compiler, browser, hosted service or PDF library is required to run the CLI.
- **Print fonts:** the PDFs refer to the PDF base font names Helvetica and
  Helvetica-Bold. They do not embed font programs. The sample preview is a
  rasterized Poppler render with Noto Sans Regular/Bold substituted locally.
  Noto Sans is by Google, under the [SIL Open Font License 1.1](https://openfontlicense.org/open-font-license-official-text/);
  its document exception applies to rendered documents. No font or vector
  glyph collection is bundled. Rendering on other systems may differ.

Platform names describe use cases and local presets only. No affiliation,
sponsorship, platform certification or endorsement is implied.
