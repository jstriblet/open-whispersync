"""Read (and, gated, write) the Calibre-Web Kobo reading state in app.db.

The live sync write is performed by the patched calibre-web cps/kobo.py during a native
Kobo sync (per the architecture). This module's write_bookmark() exists for
completeness / the web UI, but is GATED: it only writes when
WHISPERSYNC_ALLOW_DB_WRITE=1 AND approved=True. Reads are always allowed and open the
db read-only.
"""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone

from . import config


def _to_epoch(dt_str) -> float | None:
    if not dt_str:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(dt_str, fmt).replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            continue
    return None


def _ro_conn():
    con = sqlite3.connect(f"file:{config.CALIBRE_DB}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def get_kobo_state(book_id, user_id: int | None = None) -> dict | None:
    user_id = config.KOBO_USER_ID if user_id is None else user_id
    con = _ro_conn()
    try:
        rs = con.execute(
            "SELECT * FROM kobo_reading_state WHERE book_id=? AND user_id=?",
            (int(book_id), user_id)).fetchone()
        if not rs:
            return None
        bm = con.execute(
            "SELECT * FROM kobo_bookmark WHERE kobo_reading_state_id=?",
            (rs["id"],)).fetchone()
    finally:
        con.close()
    if not bm:
        return {"reading_state_id": rs["id"], "location_source": None,
                "location_value": None, "progress_percent": None,
                "content_source_progress_percent": None, "last_modified": None}
    return {
        "reading_state_id": rs["id"],
        "location_source": bm["location_source"],
        "location_type": bm["location_type"],
        "location_value": bm["location_value"],
        "progress_percent": bm["progress_percent"],
        "content_source_progress_percent": bm["content_source_progress_percent"],
        "last_modified": _to_epoch(bm["last_modified"]),
        "last_modified_str": bm["last_modified"],
    }


def write_bookmark(book_id, locator: dict, user_id: int | None = None,
                   approved: bool = False) -> dict:
    """GATED write of a Kobo bookmark. Raises unless env flag + approved are both set."""
    if os.environ.get("WHISPERSYNC_ALLOW_DB_WRITE") != "1" or not approved:
        raise PermissionError(
            "app.db write is gated: needs WHISPERSYNC_ALLOW_DB_WRITE=1 and "
            "approved=True (explicit owner approval). Refusing to write kobo_bookmark.")
    user_id = config.KOBO_USER_ID if user_id is None else user_id
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")
    con = sqlite3.connect(config.CALIBRE_DB)
    try:
        rs = con.execute(
            "SELECT id FROM kobo_reading_state WHERE book_id=? AND user_id=?",
            (int(book_id), user_id)).fetchone()
        if not rs:
            raise RuntimeError("no kobo_reading_state row; refusing to create one")
        rsid = rs[0]
        con.execute(
            """UPDATE kobo_bookmark SET last_modified=?, location_source=?,
               location_type='KoboSpan', location_value=?, progress_percent=?,
               content_source_progress_percent=? WHERE kobo_reading_state_id=?""",
            (now, locator["location_source"], locator["location_value"],
             locator["progress_percent"], locator["content_source_progress_percent"],
             rsid))
        con.execute("UPDATE kobo_reading_state SET last_modified=?, priority_timestamp=? "
                    "WHERE id=?", (now, now, rsid))
        con.commit()
    finally:
        con.close()
    return {"ok": True, "reading_state_id": rsid}
