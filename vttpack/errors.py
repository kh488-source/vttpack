"""Structured error classes, exit codes, and canonical warning codes for VTTPack."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# Canonical CLI exit codes
EXIT_OK = 0
EXIT_RUNTIME_ERROR = 1
EXIT_INPUT_ERROR = 2
EXIT_QA_GATE_FAILED = 3

# Error codes -> default exit codes
ERR_INVALID_JSON = "ERR_INVALID_JSON"
ERR_SCHEMA_MISSING_FIELD = "ERR_SCHEMA_MISSING_FIELD"
ERR_INVALID_IMAGE_PAYLOAD = "ERR_INVALID_IMAGE_PAYLOAD"
ERR_INVALID_RESOLUTION = "ERR_INVALID_RESOLUTION"
ERR_INVALID_NUMERIC = "ERR_INVALID_NUMERIC"
ERR_UNSAFE_PATH = "ERR_UNSAFE_PATH"
ERR_IMAGE_TOO_LARGE = "ERR_IMAGE_TOO_LARGE"
ERR_INPUT_TOO_LARGE = "ERR_INPUT_TOO_LARGE"
ERR_NAME_COLLISION = "ERR_NAME_COLLISION"
ERR_INVALID_ARGS = "ERR_INVALID_ARGS"
ERR_NO_SUPPORTED_INPUTS = "ERR_NO_SUPPORTED_INPUTS"
ERR_GRID_DIMENSION_MISMATCH = "ERR_GRID_DIMENSION_MISMATCH"
ERR_VARIANT_GRID_MISMATCH = "ERR_VARIANT_GRID_MISMATCH"
ERR_BUDGET_EXCEEDED = "ERR_BUDGET_EXCEEDED"
ERR_STRICT_WARNINGS = "ERR_STRICT_WARNINGS"
ERR_PRINT_PAGE_LIMIT = "ERR_PRINT_PAGE_LIMIT"  # v1.0.1: runaway print tiling guard
ERR_OUTPUT_CONFLICT = "ERR_OUTPUT_CONFLICT"  # v1.0.1: output path type conflict at commit

# Warning codes
WARN_GRID_DIMENSION_MISMATCH = "WARN_GRID_DIMENSION_MISMATCH"
WARN_VARIANT_GRID_MISMATCH = "WARN_VARIANT_GRID_MISMATCH"
WARN_DEGENERATE_WALL_PRUNED = "WARN_DEGENERATE_WALL_PRUNED"
WARN_WALL_OUT_OF_BOUNDS = "WARN_WALL_OUT_OF_BOUNDS"
WARN_MALFORMED_PORTAL_SKIPPED = "WARN_MALFORMED_PORTAL_SKIPPED"
WARN_BAKED_LIGHTING_WITH_LIGHTS = "WARN_BAKED_LIGHTING_WITH_LIGHTS"
WARN_ROLL20_MARKETPLACE_LOW_PPI = "WARN_ROLL20_MARKETPLACE_LOW_PPI"
WARN_ROLL20_MARKETPLACE_NOT_DIVISIBLE_70 = "WARN_ROLL20_MARKETPLACE_NOT_DIVISIBLE_70"
WARN_ROLL20_MARKETPLACE_OVERSIZED_GRID = "WARN_ROLL20_MARKETPLACE_OVERSIZED_GRID"
WARN_WEBGL_TEXTURE_OVER_4096 = "WARN_WEBGL_TEXTURE_OVER_4096"
WARN_WEBGL_TEXTURE_OVER_8192 = "WARN_WEBGL_TEXTURE_OVER_8192"
WARN_WEBGL_TEXTURE_OVER_16384 = "WARN_WEBGL_TEXTURE_OVER_16384"
WARN_LARGE_UVTT = "WARN_LARGE_UVTT"
WARN_STEM_SANITIZED = "WARN_STEM_SANITIZED"
WARN_DOWNSCALED_FOR_BUDGET = "WARN_DOWNSCALED_FOR_BUDGET"
WARN_GRID_ASSUMED = "WARN_GRID_ASSUMED"  # v1.0.1: raster grid not from explicit metadata/args


@dataclass
class WarningEntry:
    code: str
    message: str
    source: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.source:
            d["source"] = self.source
        if self.details:
            d["details"] = self.details
        return d


class VTTPackError(Exception):
    """Expected, user-facing error with deterministic code and exit status."""

    def __init__(
        self,
        code: str,
        message: str,
        exit_code: int = EXIT_INPUT_ERROR,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = exit_code
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": "error",
            "error_code": self.code,
            "exit_code": self.exit_code,
            "message": self.message,
            "details": self.details,
        }


ERR_GRID_REQUIRED = "ERR_GRID_REQUIRED"
ERR_VERIFY = "ERR_VERIFY"
ERR_OUTPUT_TOO_LARGE = "ERR_OUTPUT_TOO_LARGE"
