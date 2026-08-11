"""Load an alignment map and do bidirectional position lookups.

audio seconds -> Kobo locator: find the fragment whose [audio_start, audio_end)
    contains t (nearest fragment if in a gap), emit its locator + percents.
Kobo locator -> audio seconds: find the fragment matching (source, value), emit
    its audio_start.
"""
from __future__ import annotations

import bisect
import json
from pathlib import Path

from . import config


class BookMap:
    def __init__(self, data: dict):
        self.data = data
        self.book_id = data.get("calibre_book_id")
        self.frags = data.get("fragments", [])
        self.frags.sort(key=lambda f: f["audio_start"])
        self._starts = [f["audio_start"] for f in self.frags]
        self._by_locator = {
            (f["location_source"], f["location_value"]): f for f in self.frags
        }

    # ---- audio -> kobo ----
    def audio_to_locator(self, t: float) -> dict | None:
        if not self.frags:
            return None
        i = bisect.bisect_right(self._starts, t) - 1
        if i < 0:
            i = 0
        f = self.frags[i]
        # if t is past this fragment's end and there's a next, the reader is really at
        # the boundary; keep the fragment whose start<=t (i) — that's where audio is.
        return {
            "location_source": f["location_source"],
            "location_value": f["location_value"],
            "progress_percent": f["book_percent"],
            "content_source_progress_percent": f["chapter_percent"],
            "audio_start": f["audio_start"],
            "audio_end": f["audio_end"],
        }

    # ---- kobo -> audio ----
    def locator_to_audio(self, source: str, value: str) -> dict | None:
        f = self._by_locator.get((source, value))
        if f is None:
            # value might be present under a different source path spelling; try value-only
            cands = [x for x in self.frags if x["location_value"] == value]
            if len(cands) == 1:
                f = cands[0]
        if f is None:
            return None
        return {
            "audio_start": f["audio_start"],
            "audio_end": f["audio_end"],
            "progress_percent": f["book_percent"],
            "content_source_progress_percent": f["chapter_percent"],
            "location_source": f["location_source"],
            "location_value": f["location_value"],
        }


def map_path(book_id) -> Path:
    return config.MAPS_DIR / f"{book_id}.json"


def has_map(book_id) -> bool:
    return map_path(book_id).exists()


def load_map(book_id) -> BookMap | None:
    p = map_path(book_id)
    if not p.exists():
        return None
    return BookMap(json.loads(p.read_text()))
