"""Bound the total work of a local invocation, not just any one image."""
from __future__ import annotations

from dataclasses import dataclass

from .errors import ERR_IMAGE_TOO_LARGE, ERR_INPUT_TOO_LARGE, VTTPackError

MIB = 1024 * 1024
MAX_MAP_BYTES = 32 * MIB
MAX_BATCH_BYTES = 64 * MIB
MAX_MAP_PIXELS = 24_000_000
MAX_BATCH_PIXELS = 48_000_000
MAX_EDGE = 12_000
MAX_ENTRIES = 1024
MAX_FILES = 32
MAX_JSON_DEPTH = 48
MAX_JSON_MARKS = 300_000
MAX_OUTPUT_BYTES = 512 * MIB
MAX_MANIFEST_BYTES = 8 * MIB
MAX_BATCH_TILES = 1000


@dataclass
class InputBudget:
    """Charged before file reads and before decoding the full pixel buffer."""
    file_count: int = 0
    input_bytes: int = 0
    pixels: int = 0

    def charge_bytes(self, size: int, limit: int) -> None:
        self.file_count += 1
        self.input_bytes += size
        if self.file_count > MAX_FILES or size > min(MAX_MAP_BYTES, limit) or self.input_bytes > MAX_BATCH_BYTES:
            raise VTTPackError(
                ERR_INPUT_TOO_LARGE,
                f"Split this batch: max {MAX_FILES} files, {min(MAX_MAP_BYTES, limit):,} bytes each, "
                f"{MAX_BATCH_BYTES:,} bytes total.",
            )

    def charge_pixels(self, pixels: int) -> None:
        self.pixels += pixels
        if self.pixels > MAX_BATCH_PIXELS:
            raise VTTPackError(ERR_IMAGE_TOO_LARGE, f"Batch exceeds {MAX_BATCH_PIXELS:,} total pixels.")
