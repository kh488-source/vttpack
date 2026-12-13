"""Offline verification of the files VTTPack built, without opening archives."""
from __future__ import annotations

import hashlib
from pathlib import Path
import re

from .errors import ERR_VERIFY, EXIT_QA_GATE_FAILED, VTTPackError
from .jsonio import read_json
from .limits import MAX_MANIFEST_BYTES, MAX_OUTPUT_BYTES
from .security import ensure_safe_zip_member_name, require_link_free

CHECKSUMS = "release.sha256"
JSON_MANIFEST = "release_manifest.json"
CSV_MANIFEST = "release_manifest.csv"
_DIGEST = re.compile(r"[0-9a-f]{64}")


def _fail(message: str) -> None:
    raise VTTPackError(ERR_VERIFY, message, EXIT_QA_GATE_FAILED)


def _regular(root: Path, name: str, limit: int) -> Path:
    path = root / ensure_safe_zip_member_name(name)
    require_link_free(path)
    if not path.is_file() or path.stat().st_size > limit:
        _fail(f"Missing or oversized member: {name}.")
    return path


def file_digest(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def checksum_text(digests: dict[str, str]) -> bytes:
    return "".join(f"{digests[name]}  {name}\n" for name in sorted(digests)).encode("ascii")


def _read_checksums(root: Path, name: str) -> dict[str, str]:
    entries = {}
    try:
        raw = _regular(root, name, 256 * 1024).read_text(encoding="ascii")
    except UnicodeDecodeError:
        _fail("Expected ASCII checksums.")
    for line in raw.splitlines():
        sha, _, member = line.partition("  ")
        if not _DIGEST.fullmatch(sha) or member in entries:
            _fail("Malformed or duplicate checksum.")
        entries[ensure_safe_zip_member_name(member)] = sha
    return entries


def verify_release(directory: Path) -> dict:
    """Check the known inventory. A local checksum is not a signature."""
    root = require_link_free(directory)
    if not root.is_dir():
        _fail("Expected a release directory.")
    checks = _read_checksums(root, CHECKSUMS)
    for name in (JSON_MANIFEST, CSV_MANIFEST):
        path = _regular(root, name, MAX_MANIFEST_BYTES)
        if checks.get(name) != file_digest(path):
            _fail(f"Checksum mismatch: {name}.")
    doc = read_json((root / JSON_MANIFEST).read_bytes())
    if not isinstance(doc, dict) or doc.get("tool") != "vttpack" or doc.get("schema_version") != "1.1":
        _fail("Expected a VTTPack schema 1.1 manifest.")
    artifacts = doc.get("artifacts")
    if not isinstance(artifacts, list) or not artifacts or len(artifacts) != doc.get("artifact_count"):
        _fail("Invalid artifact count.")
    seen = {JSON_MANIFEST, CSV_MANIFEST}
    total = 0
    for item in artifacts:
        if not isinstance(item, dict):
            _fail("Invalid artifact entry.")
        name = ensure_safe_zip_member_name(item.get("rel_path"))
        if name.count("/") != 1 or name in seen or name.partition("/")[0] != item.get("target"):
            _fail("Duplicate or invalid artifact path.")
        seen.add(name)
        path = _regular(root, name, MAX_OUTPUT_BYTES)
        size = path.stat().st_size
        cap = item.get("cap_bytes")
        total += size
        if size != item.get("byte_size") or total > MAX_OUTPUT_BYTES:
            _fail(f"Byte count mismatch: {name}.")
        if cap is not None and (type(cap) is not int or not 0 < size <= cap):
            _fail(f"Byte cap mismatch: {name}.")
        if name not in checks or checks[name] != item.get("sha256") or checks[name] != file_digest(path):
            _fail(f"Checksum mismatch: {name}.")
    if seen != set(checks):
        _fail("Checksum list differs from the manifest inventory.")

    # An extracted pack has no sibling ZIP. If an archive or its sidecar
    # exists, require both files. Never extract or trust a member path.
    archives = [p for p in root.iterdir() if p.name.endswith((".zip", ".zip.sha256"))]
    archive_name = None
    if archives:
        zips = [p for p in archives if p.suffix == ".zip"]
        if len(archives) != 2 or len(zips) != 1:
            _fail("Expected one ZIP with its matching .zip.sha256 file.")
        archive_name = zips[0].name
        archive = _regular(root, archive_name, MAX_OUTPUT_BYTES + 16 * 1024 * 1024)
        if _read_checksums(root, archive_name + ".sha256") != {archive_name: file_digest(archive)}:
            _fail("Archive checksum mismatch.")
    return {"status": "PASS", "artifact_count": len(artifacts), "artifact_bytes": total,
            "manifests_checked": 2, "archive_checked": archive_name}
