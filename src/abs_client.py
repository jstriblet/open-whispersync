"""Audiobookshelf API client.

Reads are always allowed. The single WRITE (pushing a listening position) is gated
twice: it only runs when WHISPERSYNC_ALLOW_ABS_WRITE=1 AND the caller passes
approved=True. Until the owner explicitly approves the first live position push, the
write path raises so nothing can move the audiobook silently.
"""
from __future__ import annotations

import os
from urllib.parse import quote

import requests

from . import config
from .validate import check_abs_id

TIMEOUT = 10


def _progress_url(library_item_id: str) -> str:
    """Build the per-item progress URL. The id is validated and fully percent-encoded so
    it can never escape /api/me/progress/ (VELNAR security report)."""
    check_abs_id(library_item_id, "library_item_id")
    return f"{config.ABS_URL}/api/me/progress/{quote(library_item_id, safe='')}"


def _headers():
    return {"Authorization": f"Bearer {config.ABS_TOKEN}",
            "Content-Type": "application/json"}


def get_progress(library_item_id: str) -> dict | None:
    """GET current listening progress. Returns {'current_time','last_update'} or None."""
    url = _progress_url(library_item_id)
    r = requests.get(url, headers=_headers(), timeout=TIMEOUT)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    d = r.json()
    lu = d.get("lastUpdate")
    return {
        "current_time": d.get("currentTime"),
        "last_update": (lu / 1000.0 if lu else None),   # ABS lastUpdate is ms epoch
        "progress": d.get("progress"),
        "is_finished": d.get("isFinished"),
        "raw": d,
    }


def post_progress(library_item_id: str, current_time: float, approved: bool = False) -> dict:
    """GATED write. Pushes currentTime to ABS. Raises unless both the env flag and the
    per-call approved flag are set."""
    check_abs_id(library_item_id, "library_item_id")
    if os.environ.get("WHISPERSYNC_ALLOW_ABS_WRITE") != "1" or not approved:
        raise PermissionError(
            "ABS position write is gated: needs WHISPERSYNC_ALLOW_ABS_WRITE=1 and "
            "approved=True (explicit owner approval). Refusing to POST.")
    url = _progress_url(library_item_id)
    r = requests.patch(url, headers=_headers(),
                       json={"currentTime": float(current_time)}, timeout=TIMEOUT)
    r.raise_for_status()
    return {"ok": True, "current_time": current_time}
