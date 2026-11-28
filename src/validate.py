"""Input validation shared by the API and the map builder.

Security fix for the VELNAR report: Audiobookshelf ids are interpolated into ABS API
URLs that carry the owner's ABS token, and registry paths are opened by the map builder.
Both must be constrained so a crafted registry entry cannot reach other ABS endpoints
or read files outside the media / work directories.
"""
from __future__ import annotations

import re
from pathlib import Path

ABS_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def is_valid_abs_id(value) -> bool:
    return isinstance(value, str) and bool(ABS_ID_RE.fullmatch(value))


def check_abs_id(value, field: str = "abs id") -> str:
    """Return value if it is a safe ABS id, else raise ValueError."""
    if not is_valid_abs_id(value):
        raise ValueError(f"invalid {field}: must match {ABS_ID_RE.pattern}")
    return value


def confine_path(value, roots, field: str = "path") -> Path:
    """Resolve value and require it to sit inside one of roots. Raise ValueError if not."""
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError(f"invalid {field}")
    p = Path(value).resolve()
    for root in roots:
        # Path.is_relative_to needs 3.9; the image is Python 3.8 (aeneas), so use
        # relative_to, which raises ValueError when p is outside root.
        try:
            p.relative_to(Path(root).resolve())
            return p
        except ValueError:
            continue
    raise ValueError(f"{field} must be inside {', '.join(str(r) for r in roots)}")
