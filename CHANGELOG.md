# Release notes

## 1.1.0rc1

A CLI-only candidate for preparing existing maps. Try the included Tidegate
pair and compare your results with [the reference run](docs/verification.md).

**If you used 1.0.1:** choose a fresh output directory each time. Existing
folders, including empty ones, are no longer merge targets. The parent must
exist and support hard links. The desktop GUI and launchers are not included.
The tested dependency baseline is Python 3.12 and Pillow 13.

- Check finished files with `verify`. Manifest schema 1.1 adds a companion
  checksum list and an optional separate ZIP digest. ZIP output is streamed.
- Reject ambiguous map names, duplicate JSON fields, inconsistent grids,
  animated images, unsupported formats and mismatched variants. Inspection
  can still display a mismatched header for diagnosis. Batches are bounded.
- Print targets now refuse an assumed raster scale. An explicit grid takes
  precedence over the filename. The guide explains narrow edge tiles.
  Thin-margin exports suppress labels that would cover map pixels.
- The marketplace JPEG is opt-in, not part of the default pair of raster
  formats. Marketplace warnings no longer stop unrelated strict builds.
  The quality search retains only the best payload and checks remaining
  qualities before declaring that a byte target is impossible.
- New synthetic day/dusk example, physical calibration checks and isolated
  console-entry tests. The sample uses PNG inside UVTT and a conservative
  custom JPEG limit. Ordinary UVTT repacking still defaults to WebP.

**Unverified:** physical print fidelity, native VTT imports, platform upload
limits, native Windows/macOS operation, and portability to other codec builds.
No GUI or package registry release accompanies this source tree.
