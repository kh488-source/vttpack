"""Strict, bounded JSON for map metadata and release manifests."""
from __future__ import annotations

import json
import math
import re
from typing import Any

from .errors import ERR_INVALID_JSON, ERR_INVALID_NUMERIC, VTTPackError
from .limits import MAX_JSON_DEPTH, MAX_JSON_MARKS

# Base64 image strings contain no delimiters. Ignore quoted text without
# making a second, potentially very large, copy of the JSON document.
_MARKS = re.compile(r'["\\{}\[\],:]')


def _check_structure(text: str) -> None:
    depth = marks = 0
    quoted = False
    escaped_at = -1
    for match in _MARKS.finditer(text):
        if match.start() == escaped_at:
            continue
        token = match.group()
        if token == '"':
            quoted = not quoted
        elif quoted:
            if token == "\\":
                escaped_at = match.start() + 1
        else:
            marks += 1
            if token in "[{":
                depth += 1
            elif token in "]}":
                depth -= 1
            if depth > MAX_JSON_DEPTH or marks > MAX_JSON_MARKS:
                raise VTTPackError(ERR_INVALID_JSON, "JSON exceeds the depth or structure limit.")


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise VTTPackError(ERR_INVALID_JSON, "Duplicate JSON field.")
        result[key] = value
    return result


def _number(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise VTTPackError(ERR_INVALID_NUMERIC, "Non-finite JSON number.")
    return value


def read_json(raw: bytes) -> Any:
    try:
        text = raw.decode("utf-8")
        _check_structure(text)
        return json.loads(text, object_pairs_hook=_object, parse_float=_number, parse_constant=_number)
    except (ValueError, RecursionError) as exc:
        raise VTTPackError(ERR_INVALID_JSON, "Expected well-formed UTF-8 JSON.") from exc
