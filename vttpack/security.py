"""Security, path sanitization, symlink safety, reserved-name checks, and fresh-directory publishing."""
from __future__ import annotations

import os
import re
import tempfile
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .errors import ERR_INPUT_TOO_LARGE, ERR_OUTPUT_CONFLICT, ERR_UNSAFE_PATH, EXIT_INPUT_ERROR, VTTPackError
from .limits import InputBudget

WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)

_SAFE_STEM_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_DRIVE_LETTER_RE = re.compile(r"^[A-Za-z]:")


def validate_no_traversal_raw(raw_name: str, field_name: str = "path") -> None:
    """Reject obvious path-traversal tokens, drive letters, null bytes, and path separators."""
    if not isinstance(raw_name, str) or not raw_name.strip():
        raise VTTPackError(
            ERR_UNSAFE_PATH,
            f"Empty or non-string {field_name} is not allowed.",
            EXIT_INPUT_ERROR,
            {"field": field_name},
        )
    if "\x00" in raw_name:
        raise VTTPackError(
            ERR_UNSAFE_PATH,
            f"Null byte detected in {field_name}.",
            EXIT_INPUT_ERROR,
            {"field": field_name},
        )
    if raw_name.startswith(("/", "\\")) or _DRIVE_LETTER_RE.match(raw_name):
        raise VTTPackError(
            ERR_UNSAFE_PATH,
            f"Absolute path or drive prefix rejected in {field_name}: {raw_name!r}",
            EXIT_INPUT_ERROR,
            {"field": field_name, "value": raw_name},
        )
    normalized_slashes = raw_name.replace("\\", "/")
    parts = normalized_slashes.split("/")
    if any(p == ".." for p in parts) or "/" in normalized_slashes:
        raise VTTPackError(
            ERR_UNSAFE_PATH,
            f"Path traversal or directory separator rejected in {field_name}: {raw_name!r}",
            EXIT_INPUT_ERROR,
            {"field": field_name, "value": raw_name},
        )


def sanitize_output_stem(raw_stem: str, reject_traversal: bool = True) -> tuple[str, bool]:
    """Convert an arbitrary map stem into a safe, cross-platform ASCII filename stem.

    Returns (safe_stem, was_modified).
    Raises ERR_UNSAFE_PATH if traversal/separators/null bytes or Windows reserved device names are present.
    """
    if reject_traversal:
        validate_no_traversal_raw(raw_stem, "map stem")

    # Check Windows reserved name BEFORE and AFTER sanitization (base before first dot)
    raw_base = raw_stem.split(".", 1)[0].strip().upper()
    if raw_base in WINDOWS_RESERVED_NAMES:
        raise VTTPackError(
            ERR_UNSAFE_PATH,
            f"Reserved Windows device name rejected as output stem: {raw_stem!r}",
            EXIT_INPUT_ERROR,
            {"value": raw_stem},
        )

    # Transliterate Unicode cleanly to ASCII (e.g. Café -> Cafe)
    nfkd = unicodedata.normalize("NFKD", raw_stem)
    ascii_only = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    cleaned_chars = []
    for ch in ascii_only:
        if ch.isascii() and (ch.isalnum() or ch in "._-"):
            cleaned_chars.append(ch)
        else:
            cleaned_chars.append("_")
    cleaned = re.sub(r"_+", "_", "".join(cleaned_chars)).strip("._-")
    if not cleaned:
        cleaned = "map_asset"

    cleaned_base = cleaned.split(".", 1)[0].upper()
    if cleaned_base in WINDOWS_RESERVED_NAMES:
        raise VTTPackError(
            ERR_UNSAFE_PATH,
            f"Sanitized stem resolves to reserved Windows device name: {cleaned!r}",
            EXIT_INPUT_ERROR,
            {"value": raw_stem, "sanitized": cleaned},
        )

    if len(cleaned) > 90:
        raise VTTPackError(ERR_UNSAFE_PATH, "Use a map or variant label of at most 90 ASCII characters.")
    if not _SAFE_STEM_RE.fullmatch(cleaned):
        raise VTTPackError(
            ERR_UNSAFE_PATH,
            f"Stem failed final safe-character validation: {cleaned!r}",
            EXIT_INPUT_ERROR,
            {"value": raw_stem},
        )

    return cleaned, (cleaned != raw_stem)


def ensure_within_root(root: Path, candidate: Path, label: str = "output path") -> Path:
    """Assert that candidate resolves strictly inside root (prevents traversal & symlink escape)."""
    root_resolved = root.resolve()
    cand_resolved = candidate.resolve()
    try:
        common = Path(os.path.commonpath([str(root_resolved), str(cand_resolved)]))
    except ValueError as exc:
        raise VTTPackError(
            ERR_UNSAFE_PATH,
            f"{label} escapes root directory: {candidate}",
            EXIT_INPUT_ERROR,
            {"root": str(root_resolved), "candidate": str(cand_resolved)},
        ) from exc
    if common != root_resolved:
        raise VTTPackError(
            ERR_UNSAFE_PATH,
            f"{label} escapes root directory: {candidate}",
            EXIT_INPUT_ERROR,
            {"root": str(root_resolved), "candidate": str(cand_resolved)},
        )
    return cand_resolved


def require_link_free(path: Path) -> Path:
    """No symbolic-link components. Callers must control the parent directory."""
    for p in (path, *path.parents):
        if p.is_symlink():
            raise VTTPackError(ERR_UNSAFE_PATH, "Use a local path without symbolic links.")
    return path.resolve()


def ensure_safe_input_file(input_root: Path, file_path: Path) -> Path:
    require_link_free(file_path)
    return ensure_within_root(input_root, file_path, "input file")


def read_input(path: Path, max_bytes: int, budget: InputBudget) -> bytes:
    """Bound the read itself even if a file changed since initial discovery."""
    require_link_free(path)
    if not path.is_file():
        raise VTTPackError(ERR_UNSAFE_PATH, "Expected a regular input file.")
    size = path.stat().st_size
    budget.charge_bytes(size, max_bytes)
    with path.open("rb") as handle:
        raw = handle.read(size + 1)
    if len(raw) != size:
        raise VTTPackError(ERR_INPUT_TOO_LARGE, "Input changed during read. Retry with stable local files.")
    return raw


def ensure_safe_zip_member_name(rel_posix: str) -> str:
    """Only path components that VTTPack itself can generate are valid."""
    if not isinstance(rel_posix, str) or not rel_posix:
        raise VTTPackError(ERR_UNSAFE_PATH, "Invalid release member.")
    for part in rel_posix.split("/"):
        if (not _SAFE_STEM_RE.fullmatch(part) or len(part) > 255 or part.startswith(".")
                or part.endswith(".") or part.split(".", 1)[0].upper() in WINDOWS_RESERVED_NAMES):
            raise VTTPackError(ERR_UNSAFE_PATH, "Invalid release member component.")
    return rel_posix


def check_new_directory(out_dir: Path) -> Path:
    if out_dir.is_symlink() or out_dir.exists():
        raise VTTPackError(ERR_OUTPUT_CONFLICT, "Output already exists. Choose a new folder name.")
    parent = require_link_free(out_dir.parent)
    if not parent.is_dir() or out_dir.name in {"", ".", ".."}:
        raise VTTPackError(ERR_OUTPUT_CONFLICT, "Choose a new folder in an existing local parent directory.")
    return parent / out_dir.name


def _publish(stage: Path, dest: Path) -> None:
    """Claim a fresh directory, then link each owned file without replacement.

    A failed commit rolls back only links to this stage. Never recursively
    delete the user's destination or replace a competing writer's file.
    """
    try:
        dest.mkdir(mode=0o700)
    except FileExistsError as exc:
        raise VTTPackError(ERR_OUTPUT_CONFLICT, "Another writer already created the output.") from exc
    dirs = [dest]
    links: list[tuple[Path, Path]] = []
    try:
        # Publish the manifest last: its presence is the completion marker.
        paths = sorted(stage.rglob("*"), key=lambda p: (p.name == "release_manifest.json", p))
        for src in paths:
            dst = dest / src.relative_to(stage)
            if src.is_dir():
                dst.mkdir(mode=0o700)
                dirs.append(dst)
            else:
                os.link(src, dst)
                links.append((src, dst))
    except BaseException as exc:
        for src, dst in reversed(links):
            try:
                if not dst.is_symlink() and dst.samefile(src):
                    dst.unlink()
            except OSError:
                pass
        for folder in reversed(dirs):
            try:
                folder.rmdir()  # only when empty
            except OSError:
                pass
        if isinstance(exc, FileExistsError):
            raise VTTPackError(ERR_OUTPUT_CONFLICT, "An output member already exists.") from exc
        raise


@contextmanager
def output_staging(out_dir: Path) -> Iterator[Path]:
    """Create no destination until generation and QA have succeeded."""
    dest = check_new_directory(out_dir)
    with tempfile.TemporaryDirectory(prefix=".vttpack_stage_", dir=dest.parent) as tmp:
        stage = Path(tmp)
        yield stage
        _publish(stage, dest)
