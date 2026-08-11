"""whispersync hook for calibre-web's cps/kobo.py.

This is the THIN addition described in the design spec. It is NOT applied to the live
calibre-web container automatically — deploying it (editing the bind-mounted kobo.py and
restarting calibre-web) is a separate, approval-gated step.

--------------------------------------------------------------------------------------
HOW TO DEPLOY
--------------------------------------------------------------------------------------
1. Paste the `whispersync_reconcile` function below into
   your calibre-web-patches/kobo.py (top-level, near the other helpers).
   It relies on names already imported there: `datetime`, `timezone`, `ub`, `log`.
   Add `import os` and `import requests` at the top if not already present
   (requests IS already a calibre-web dependency).

2. In HandleSyncRequest(), fetch the mapped-id set once, just before the
   `for book in books:` loop (currently ~line 211):

       whispersync_mapped = _whispersync_mapped_ids()

   Then INSIDE the loop, immediately after
       kobo_reading_state = get_or_create_reading_state(book.Books.id)
   (currently ~line 216) add:

       if book.Books.id in whispersync_mapped:
           whispersync_reconcile(book.Books.id, kobo_reading_state)

   Placing it before the existing
       `if kobo_reading_state.last_modified > sync_token.reading_state_last_modified:`
   check means a pulled audio position (which bumps last_modified to now) is picked up
   and returned to the Kobo in the SAME sync.

3. Set env on the calibre-web container (so it can reach whispersync):
       WHISPERSYNC_URL=http://YOUR-SERVER-IP:3005   (default if unset)

4. Restart calibre-web. Watch calibre-web.log for `whispersync:` lines.

--------------------------------------------------------------------------------------
SAFETY
--------------------------------------------------------------------------------------
- The hook NEVER raises into the sync path: any error (whispersync down, timeout, bad
  data) is caught and logged, and the normal Kobo sync proceeds untouched.
- Column orientation is fixed and correct (verified against book 129's live bookmark):
      progress_percent               = whole-book %   (map book_percent)
      content_source_progress_percent = within-chapter % (map chapter_percent)
- The audio->Kobo direction writes kobo_bookmark locally (Calibre-side).
  The Kobo->audio direction is handled INSIDE whispersync, whose ABS POST is itself
  gated (WHISPERSYNC_ALLOW_ABS_WRITE) — the hook never touches Audiobookshelf.
- "Never move backward" is enforced by whispersync's reconcile(); the hook only applies
  what whispersync returns as `pull_to_kobo`.
"""
import os
import requests

# NOTE: when pasted into kobo.py these come from that module's existing imports:
#   from datetime import datetime, timezone
#   import cps.ub as ub   (as `ub`)
#   log = logging.getLogger(...)


def _whispersync_base():
    return os.environ.get("WHISPERSYNC_URL", "http://YOUR-SERVER-IP:3005").rstrip("/")


def _whispersync_mapped_ids():
    """Set of calibre book ids that have a built map. Empty set on any error, so the
    hook is a complete no-op when whispersync is unavailable."""
    try:
        r = requests.get(f"{_whispersync_base()}/api/mapped-ids", timeout=3)
        if r.status_code == 200:
            return {int(x) for x in r.json().get("ids", []) if str(x).isdigit()}
    except Exception as e:  # noqa: BLE001
        log.debug("whispersync: mapped-ids fetch failed: %s", e)
    return set()


def whispersync_reconcile(book_id, kobo_reading_state):
    """Reconcile one mapped book against Audiobookshelf during a Kobo sync.

    If Audiobookshelf is the newer side, translate its position to a Kobo locator and
    write it into this reading state's bookmark (+bump timestamps) so the Kobo pulls it
    on THIS sync. Kobo-newer / equal / backward -> no local change.
    """
    from datetime import datetime, timezone  # local import keeps the paste self-contained
    try:
        bm = kobo_reading_state.current_bookmark
        lm = kobo_reading_state.last_modified
        payload = {"kobo": {
            "location_source": getattr(bm, "location_source", None),
            "location_value": getattr(bm, "location_value", None),
            "progress_percent": getattr(bm, "progress_percent", None),
            "content_source_progress_percent": getattr(bm, "content_source_progress_percent", None),
            "last_modified": lm.strftime("%Y-%m-%dT%H:%M:%S.%f") if lm else None,
        }}
        r = requests.post(f"{_whispersync_base()}/sync/{book_id}", json=payload, timeout=5)
        if r.status_code != 200:
            log.info("whispersync: /sync/%s -> HTTP %s", book_id, r.status_code)
            return
        dec = r.json()
        action = dec.get("action")
        log.info("whispersync: book %s decision=%s reason=%s", book_id, action, dec.get("reason"))
        if action == "pull_to_kobo":
            loc = dec["locator"]
            bm.location_source = loc["location_source"]
            bm.location_type = "KoboSpan"
            bm.location_value = loc["location_value"]
            bm.progress_percent = loc["progress_percent"]                              # whole-book
            bm.content_source_progress_percent = loc["content_source_progress_percent"]  # in-chapter
            now = datetime.now(timezone.utc)
            bm.last_modified = now
            kobo_reading_state.last_modified = now
            kobo_reading_state.priority_timestamp = now
            ub.session.merge(kobo_reading_state)
            ub.session_commit()
            log.info("whispersync: pulled audio spot -> book %s %s @ %.1f%%",
                     book_id, loc["location_value"], loc["progress_percent"])
        # push_to_audio: handled inside whispersync (gated ABS write). Nothing local.
    except Exception as e:  # noqa: BLE001 — must never break the Kobo sync
        try:
            ub.session.rollback()
        except Exception:
            pass
        log.warning("whispersync: hook skipped for book %s: %s", book_id, e)
