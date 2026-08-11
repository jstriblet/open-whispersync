"""Newest-wins reconciliation between a Kobo reading position and an Audiobookshelf
listening position, using a book's alignment map.

Two hard guardrails, in priority order:
  1. NEVER move the reader backward. If applying the "winner" would move the losing
     device to an earlier spot than it already holds, no-op instead.
  2. Newest timestamp wins direction. Ties / missing data / missing map -> no-op.

This module is PURE: it decides what *should* happen and computes the target
positions. It performs no writes. The caller (service /sync -> patched kobo.py, and
the gated ABS POST) is responsible for any persistent change, each of which is
separately approval-gated.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class KoboState:
    location_source: str | None
    location_value: str | None
    progress_percent: float | None            # whole-book %
    content_source_progress_percent: float | None
    last_modified: float | None               # epoch seconds


@dataclass
class AudioState:
    current_time: float | None                # seconds into the whole book
    last_update: float | None                 # epoch seconds


def reconcile(bmap, kobo: KoboState, audio: AudioState) -> dict:
    """Return a decision dict:
        {action: 'push_to_audio'|'pull_to_kobo'|'noop', reason, ...targets}
    """
    if bmap is None:
        return {"action": "noop", "reason": "no map"}

    # Current audio position expressed as a whole-book % (for backward checks)
    audio_locator = (bmap.audio_to_locator(audio.current_time)
                     if audio.current_time is not None else None)
    kobo_frag = (bmap.locator_to_audio(kobo.location_source, kobo.location_value)
                 if kobo.location_value else None)

    k_ts = kobo.last_modified
    a_ts = audio.last_update

    # Decide winner by timestamp. Missing a side's timestamp -> cannot compare -> noop.
    if k_ts is None and a_ts is None:
        return {"action": "noop", "reason": "no timestamps"}
    if a_ts is not None and (k_ts is None or a_ts > k_ts):
        # AUDIO is newer -> pull audio spot down to Kobo
        if audio_locator is None:
            return {"action": "noop", "reason": "audio time not in map"}
        target_pct = audio_locator["progress_percent"]
        # never move Kobo backward
        if kobo.progress_percent is not None and target_pct < kobo.progress_percent - 0.05:
            return {"action": "noop", "reason": "would move Kobo backward",
                    "kobo_pct": kobo.progress_percent, "audio_pct": target_pct}
        return {"action": "pull_to_kobo", "reason": "audio newer",
                "locator": audio_locator, "audio_time": audio.current_time}
    if k_ts is not None and (a_ts is None or k_ts > a_ts):
        # KOBO is newer -> push Kobo spot up to Audiobookshelf
        if kobo_frag is None:
            return {"action": "noop", "reason": "kobo locator not in map"}
        target_time = kobo_frag["audio_start"]
        # never move audio backward
        if audio.current_time is not None and target_time < audio.current_time - 1.0:
            return {"action": "noop", "reason": "would move audio backward",
                    "audio_time": audio.current_time, "target_time": target_time}
        return {"action": "push_to_audio", "reason": "kobo newer",
                "audio_time": target_time, "locator": {
                    "location_source": kobo.location_source,
                    "location_value": kobo.location_value}}
    return {"action": "noop", "reason": "timestamps equal"}
