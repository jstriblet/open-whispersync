"""whispersync hook for calibre-web's cps/kobo.py.

Install with the one-command installer (recommended):

    python3 patches/install_hook.py /path/to/calibre-web/cps/kobo.py

The installer appends this file's code to kobo.py and adds four small
insertions (exact anchors, timestamped backup, --uninstall to reverse).

--------------------------------------------------------------------------------------
MANUAL INSTALL (if the installer refuses your Calibre-Web version)
--------------------------------------------------------------------------------------
1. Paste everything below this docstring into cps/kobo.py (top-level, near the other
   helpers). It relies on names kobo.py already imports: `os`, `requests`,
   `datetime`, `timezone`, `ub`, `log`.

2. In HandleSyncRequest(), just before the `for book in books:` loop:

       whispersync_mapped = whispersync_mapped_ids()

   Inside the loop, immediately after
       kobo_reading_state = get_or_create_reading_state(book.Books.id)
   add:

       if book.Books.id in whispersync_mapped:
           whispersync_forward(book.Books.id, kobo_reading_state,
                               kobo_reading_state.current_bookmark.progress_percent)

3. One-press delivery: still in HandleSyncRequest(), just before
       changed_reading_states = ub.session.query(ub.KoboReadingState)
   add a pre-pass that asserts forward for mapped books already on the device,
   stamped strictly above the device's incoming watermark (see install_hook.py's
   PREPASS block for the exact code). Without this, a fresh audio position only
   lands on the SECOND sync press.

4. Reverse direction: in HandleStateRequest(), just before
       ub.session.merge(kobo_reading_state)
   add the STATEPUT block from install_hook.py: when the device pushes its live
   position, re-assert audio if ABS is further, and push up to ABS if the device
   is further (the ABS write is gated inside the whispersync container).

5. Set WHISPERSYNC_URL=http://<whispersync-host>:3005 on the calibre-web
   container and restart it. Watch calibre-web's log for `whispersync:` lines.

--------------------------------------------------------------------------------------
SAFETY
--------------------------------------------------------------------------------------
- Position-based, FORWARD-ONLY. This is NOT raw-timestamp-wins: the device always
  stamps its live position "now", so a timestamp race always lets the device win.
  Positions (whole-book progress_percent) are compared instead, and the reader is
  only ever moved FURTHER, never backward.
- The hook NEVER raises into the sync path: any error (whispersync down, timeout,
  bad data) is caught and logged, and the normal Kobo sync proceeds untouched.
- Column orientation (verified against a live device round-trip):
      progress_percent                = whole-book %
      content_source_progress_percent = within-chapter %
- The Kobo->ABS write happens INSIDE the whispersync container and is gated there
  (WHISPERSYNC_ALLOW_ABS_WRITE) — the hook itself never touches Audiobookshelf.
"""
import os
import requests

# NOTE: when installed into kobo.py these come from that module's existing imports:
#   from datetime import datetime, timezone
#   from . import ub;  log = logger.create()

WHISPERSYNC_URL = os.environ.get("WHISPERSYNC_URL", "http://localhost:3005").rstrip("/")
WHISPERSYNC_EPS = 0.1  # minimum progress_percent gain required to assert a forward jump


def whispersync_mapped_ids():
    """Set of calibre book ids that have a built alignment map. Empty on any error."""
    try:
        r = requests.get("{}/api/mapped-ids".format(WHISPERSYNC_URL), timeout=3)
        if r.status_code == 200:
            return {int(x) for x in r.json().get("ids", []) if str(x).isdigit()}
    except Exception as e:  # noqa: BLE001
        log.debug("whispersync: mapped-ids fetch failed: %s", e)
    return set()


def whispersync_forward(book_id, kobo_reading_state, incoming_progress_percent, floor_ts=None):
    """If Audiobookshelf is further along than incoming_progress_percent, overwrite this
    reading state's bookmark with the audio locator (stamped now) and commit. Forward-only.
    Returns True iff a forward jump was asserted.

    floor_ts (optional, naive datetime): guarantees the asserted last_modified/priority is
    STRICTLY greater than this value — pass the sync token's reading_state watermark so the
    asserted state clears calibre-web's `last_modified > watermark` filter and is delivered
    in the SAME sync (one-press), not the next one."""
    try:
        r = requests.get("{}/position/{}".format(WHISPERSYNC_URL, book_id), timeout=4)
        if r.status_code != 200:
            return False
        loc = (r.json() or {}).get("locator") or {}
        audio_pct = loc.get("progress_percent")
        if audio_pct is None:
            return False
        incoming = incoming_progress_percent if incoming_progress_percent is not None else -1.0
        if audio_pct <= incoming + WHISPERSYNC_EPS:
            log.info("whispersync: book %s audio %.3f%% not ahead of device %.3f%% — no move",
                     book_id, audio_pct, incoming)
            return False  # forward-only: never move backward or sideways
        bm = kobo_reading_state.current_bookmark
        bm.location_source = loc["location_source"]
        bm.location_type = "KoboSpan"
        bm.location_value = loc["location_value"]
        bm.progress_percent = audio_pct                                              # whole-book
        bm.content_source_progress_percent = loc["content_source_progress_percent"]  # in-chapter
        # NAIVE UTC: calibre-web's sync_token.reading_state_last_modified is naive
        # (datetime.min / utcfromtimestamp); an aware datetime here would raise TypeError
        # on the `last_modified > sync_token...` comparison and 500 the sync.
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        # Guarantee strictly-greater-than-watermark so this state is SELECTED into the
        # current sync's changed-reading-states list (one-press delivery).
        if floor_ts is not None:
            try:
                if now <= floor_ts:
                    from datetime import timedelta
                    now = floor_ts + timedelta(milliseconds=1)
            except TypeError:
                pass  # floor_ts not comparable (e.g. tz-aware) — keep plain now
        bm.last_modified = now
        kobo_reading_state.last_modified = now
        kobo_reading_state.priority_timestamp = now
        ub.session.merge(kobo_reading_state)
        ub.session_commit()
        log.info("whispersync: book %s ASSERTED audio spot %s @ %.3f%% (device was %.3f%%)",
                 book_id, loc.get("location_value"), audio_pct, incoming)
        return True
    except Exception as e:  # noqa: BLE001 — must never break the Kobo sync
        try:
            ub.session.rollback()
        except Exception:
            pass
        log.warning("whispersync: forward hook skipped for book %s: %s", book_id, e)
        return False


def whispersync_push_to_abs(book_id, request_bookmark):
    """Reverse direction (Kobo->ABS). When the device pushes its live reading position, ask
    whispersync whether that position is AHEAD of the Audiobookshelf listening spot; if so,
    whispersync pushes it up to ABS. Never moves ABS backward (whispersync enforces the
    guard). The ABS write is gated inside the whispersync container
    (WHISPERSYNC_ALLOW_ABS_WRITE), and this call never breaks the state PUT."""
    try:
        loc = (request_bookmark or {}).get("Location") or {}
        payload = {"location_source": loc.get("Source"),
                   "location_value": loc.get("Value"),
                   "progress_percent": (request_bookmark or {}).get("ProgressPercent")}
        r = requests.post("{}/push-to-abs/{}".format(WHISPERSYNC_URL, book_id),
                          json=payload, timeout=5)
        if r.status_code == 200:
            log.info("whispersync: push-to-abs book %s -> %s", book_id, r.json())
        else:
            log.info("whispersync: push-to-abs book %s HTTP %s", book_id, r.status_code)
    except Exception as e:  # noqa: BLE001 — never break the state PUT
        log.warning("whispersync: push-to-abs skipped for book %s: %s", book_id, e)
