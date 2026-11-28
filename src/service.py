"""whispersync FastAPI service (port 3005).

- Web UI to list mapped books, add a book, kick off / monitor a map build.
- Read-only sync-state debug view per book.
- POST /sync/<book_id>: the endpoint the patched calibre-web cps/kobo.py calls during a
  native Kobo sync. Performs newest-wins reconciliation and returns a decision. The two
  persistent-write paths (app.db bookmark, ABS position POST) are approval-gated and OFF
  by default — this endpoint returns what SHOULD happen; it does not silently mutate.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from fastapi import FastAPI, Body, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse

from . import config, mapstore, abs_client, calibre_db
from .validate import check_abs_id, confine_path, is_valid_abs_id
from .reconcile import reconcile, KoboState, AudioState

app = FastAPI(title="whispersync")
WEB_DIR = Path(__file__).resolve().parent.parent / "web"

# in-memory handle on the most recent build subprocess per book
_BUILD_PROCS: dict[str, subprocess.Popen] = {}


def _iso_or_epoch(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    from datetime import datetime
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z",
                "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(v, fmt).timestamp()
        except ValueError:
            continue
    return None


# ---------------- web UI ----------------
@app.get("/", response_class=HTMLResponse)
def index():
    f = WEB_DIR / "index.html"
    if f.exists():
        return HTMLResponse(f.read_text())
    return HTMLResponse("<h1>whispersync</h1><p>UI missing</p>")


@app.get("/health")
def health():
    return {"ok": True, "abs_token_set": bool(config.ABS_TOKEN)}


# ---------------- book / map management ----------------
@app.get("/api/books")
def api_books():
    books = config.load_books()
    out = []
    for bid, b in books.items():
        st = _status(bid)
        out.append({
            "book_id": bid, "title": b.get("title"), "author": b.get("author"),
            "abs_library_item_id": b.get("abs_library_item_id"),
            "has_map": mapstore.has_map(bid),
            "build_state": (st or {}).get("state"),
            "build_phase": (st or {}).get("phase"),
            "chapters_done": (st or {}).get("chapters_done"),
            "chapters_total": (st or {}).get("chapters_total"),
        })
    return {"books": out}


@app.get("/api/mapped-ids")
def api_mapped_ids():
    """Lightweight list of calibre book ids that have a built map. The kobo.py hook
    fetches this once per sync so it only reconciles mapped books."""
    ids = [bid for bid in config.load_books() if mapstore.has_map(bid)]
    return {"ids": ids}


# where each registry path may point (resolved, symlinks followed)
_PATH_ROOTS = {
    "kepub_path": (config.MEDIA_ROOT,),
    "audio_path": (config.MEDIA_ROOT,),
    "abs_item_json": (config.WORK_DIR, config.MEDIA_ROOT),
}


def _abs_item_id_or_400(book: dict) -> str:
    """Return the stored ABS id, refusing (400) a stored row with an unsafe id."""
    try:
        return check_abs_id(book.get("abs_library_item_id"), "abs_library_item_id")
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/books")
def api_add_book(body: dict = Body(...)):
    bid = str(body.get("calibre_book_id") or body.get("book_id") or "").strip()
    if not bid:
        raise HTTPException(400, "calibre_book_id required")
    entry = {k: body.get(k) for k in (
        "title", "author", "kepub_path", "audio_path", "abs_library_item_id",
        "abs_media_id", "abs_library_id", "abs_item_json") if body.get(k) is not None}
    # VELNAR security report: ids go into token-bearing ABS URLs, paths are opened by
    # the map builder. Reject anything that is not a plain id or escapes the roots.
    try:
        for k in ("abs_library_item_id", "abs_media_id"):
            if k in entry:
                check_abs_id(entry[k], k)
        for k, roots in _PATH_ROOTS.items():
            if k in entry:
                confine_path(entry[k], roots, k)
    except ValueError as e:
        raise HTTPException(400, str(e))
    entry["calibre_book_id"] = int(bid) if bid.isdigit() else bid
    saved = config.upsert_book(bid, entry)
    return {"ok": True, "book_id": bid, "book": saved}


@app.post("/api/books/{book_id}/build")
def api_build(book_id: str):
    if not config.get_book(book_id):
        raise HTTPException(404, "unknown book")
    proc = _BUILD_PROCS.get(book_id)
    if proc and proc.poll() is None:
        raise HTTPException(409, "build already running")
    p = subprocess.Popen([sys.executable, "-m", "src.build_map", book_id],
                         cwd=str(Path(__file__).resolve().parent.parent))
    _BUILD_PROCS[book_id] = p
    return {"ok": True, "book_id": book_id, "pid": p.pid}


def _status(book_id):
    f = config.WORK_DIR / f"build-{book_id}.status.json"
    if f.exists():
        try:
            return json.loads(f.read_text())
        except Exception:
            return None
    return None


@app.get("/api/books/{book_id}/status")
def api_status(book_id: str):
    return _status(book_id) or {"state": "none"}


@app.get("/api/books/{book_id}/log", response_class=PlainTextResponse)
def api_log(book_id: str, lines: int = 60):
    f = config.WORK_DIR / f"build-{book_id}.log"
    if not f.exists():
        return ""
    return "\n".join(f.read_text().splitlines()[-lines:])


# ---------------- read-only sync-state debug ----------------
@app.get("/api/books/{book_id}/sync-state")
def api_sync_state(book_id: str):
    book = config.get_book(book_id)
    if not book:
        raise HTTPException(404, "unknown book")
    kobo = None
    try:
        kobo = calibre_db.get_kobo_state(book_id)
    except Exception as e:
        kobo = {"error": str(e)}
    audio = None
    if book.get("abs_library_item_id") and config.ABS_TOKEN:
        try:
            audio = abs_client.get_progress(book["abs_library_item_id"])
        except Exception as e:
            audio = {"error": str(e)}
    bmap = mapstore.load_map(book_id)
    winner = None
    if bmap and kobo and not kobo.get("error") and audio and not audio.get("error"):
        dec = reconcile(
            bmap,
            KoboState(kobo.get("location_source"), kobo.get("location_value"),
                      kobo.get("progress_percent"),
                      kobo.get("content_source_progress_percent"),
                      kobo.get("last_modified")),
            AudioState(audio.get("current_time"), audio.get("last_update")))
        winner = dec
    return {"book_id": book_id, "has_map": bool(bmap), "kobo": kobo,
            "audio": audio, "reconcile_preview": winner}


# ---------------- computed audio->Kobo position (read-only) ----------------
@app.get("/position/{book_id}")
def api_position(book_id: str):
    """Fetch the LIVE Audiobookshelf currentTime and translate it to a Kobo locator via
    the map. Read-only: computes what a pull_to_kobo would write, without writing.

    Column semantics (verified against book 129's live bookmark):
      progress_percent               = WHOLE-BOOK %   (map book_percent)
      content_source_progress_percent = WITHIN-CHAPTER % (map chapter_percent)
    """
    book = config.get_book(book_id)
    if not book:
        raise HTTPException(404, "unknown book")
    bmap = mapstore.load_map(book_id)
    if bmap is None:
        raise HTTPException(404, "no map for book")
    if not (book.get("abs_library_item_id") and config.ABS_TOKEN):
        raise HTTPException(400, "ABS not configured")
    audio = abs_client.get_progress(_abs_item_id_or_400(book))
    if not audio or audio.get("current_time") is None:
        raise HTTPException(502, "no ABS progress")
    loc = bmap.audio_to_locator(audio["current_time"])
    if loc is None:
        raise HTTPException(422, "audio time not in map")
    kobo = calibre_db.get_kobo_state(book_id)
    kobo_pct = (kobo or {}).get("progress_percent")
    return {
        "book_id": book_id,
        "audio_current_time": audio["current_time"],
        "audio_last_update": audio["last_update"],
        "locator": {
            "location_source": loc["location_source"],
            "location_type": "KoboSpan",
            "location_value": loc["location_value"],
            "progress_percent": loc["progress_percent"],                 # whole-book
            "content_source_progress_percent": loc["content_source_progress_percent"],  # in-chapter
            "audio_start": loc["audio_start"],
            "audio_end": loc["audio_end"],
        },
        "kobo_current": {
            "location_source": (kobo or {}).get("location_source"),
            "location_value": (kobo or {}).get("location_value"),
            "progress_percent": kobo_pct,
            "content_source_progress_percent": (kobo or {}).get("content_source_progress_percent"),
            "last_modified_str": (kobo or {}).get("last_modified_str"),
        },
        "is_forward_move": (kobo_pct is None or loc["progress_percent"] > kobo_pct),
    }


# ---------------- reverse direction: Kobo -> Audiobookshelf ----------------
# Rule: "if the progress percentage is ahead, write back to ABS."
# Only push when the Kobo reading position is AHEAD of the ABS listening position; never
# move ABS backward. Comparison is done in AUDIO-TIMELINE SECONDS — the only common ground
# between the two devices. (The map's book_percent is char-based and is NOT comparable to
# ABS's time-based progress, so we do not use it for this cross-device decision.)
# The actual ABS write is gated (WHISPERSYNC_ALLOW_ABS_WRITE + approved): with the flag
# unset this endpoint is a DRY RUN — it reports would_push/target_time but POSTs nothing.
_ABS_AHEAD_EPS_SEC = 2.0  # Kobo must be >2s ahead (in audio time) to push


@app.post("/push-to-abs/{book_id}")
def api_push_to_abs(book_id: str, body: dict = Body(...)):
    book = config.get_book(book_id)
    if not book:
        raise HTTPException(404, "unknown book")
    bmap = mapstore.load_map(book_id)
    if bmap is None:
        raise HTTPException(404, "no map for book")
    if not (book.get("abs_library_item_id") and config.ABS_TOKEN):
        raise HTTPException(400, "ABS not configured")
    abs_id = _abs_item_id_or_400(book)

    src = body.get("location_source")
    val = body.get("location_value")
    frag = bmap.locator_to_audio(src, val)
    if frag is None:
        return {"action": "noop", "reason": "kobo locator not in map",
                "location_value": val}
    audio = abs_client.get_progress(abs_id)
    if not audio or audio.get("current_time") is None:
        return {"action": "noop", "reason": "no abs progress"}

    duration = bmap.data.get("audio_duration") or (audio.get("raw") or {}).get("duration")
    kobo_seconds = float(frag["audio_start"])
    abs_seconds = float(audio["current_time"])
    kobo_pct_time = (kobo_seconds / duration * 100) if duration else None
    abs_pct_time = (abs_seconds / duration * 100) if duration else None

    decision = {
        "book_id": book_id,
        "location_value": val,
        "kobo_seconds": round(kobo_seconds, 3),
        "abs_seconds": round(abs_seconds, 3),
        "kobo_progress_percent": (round(kobo_pct_time, 3) if kobo_pct_time is not None else None),
        "abs_progress_percent": (round(abs_pct_time, 3) if abs_pct_time is not None else None),
    }

    # backward guard: only push when Kobo is strictly ahead of ABS (in audio seconds)
    if kobo_seconds <= abs_seconds + _ABS_AHEAD_EPS_SEC:
        decision.update(action="noop",
                        reason="kobo not ahead of abs (never move abs backward)")
        return decision

    decision.update(action="push_to_abs", would_push=True,
                    target_time=round(kobo_seconds, 3))
    live = os.environ.get("WHISPERSYNC_ALLOW_ABS_WRITE") == "1"
    try:
        abs_client.post_progress(abs_id, kobo_seconds, approved=live)
        decision["pushed"] = True
    except PermissionError as e:
        decision["pushed"] = False
        decision["gated"] = str(e)      # DRY RUN — nothing was written to ABS
    return decision


# ---------------- the calibre-web hook endpoint ----------------
@app.post("/sync/{book_id}")
def api_sync(book_id: str, body: dict = Body(default={})):
    book = config.get_book(book_id)
    if not book:
        return {"action": "noop", "reason": "unknown book"}
    bmap = mapstore.load_map(book_id)
    if bmap is None:
        return {"action": "noop", "reason": "no map"}

    k = body.get("kobo") or {}
    if k:
        kobo = KoboState(
            k.get("location_source"), k.get("location_value"),
            k.get("progress_percent"), k.get("content_source_progress_percent"),
            _iso_or_epoch(k.get("last_modified")))
    else:
        cur = calibre_db.get_kobo_state(book_id)
        kobo = KoboState(
            (cur or {}).get("location_source"), (cur or {}).get("location_value"),
            (cur or {}).get("progress_percent"),
            (cur or {}).get("content_source_progress_percent"),
            (cur or {}).get("last_modified"))

    audio = AudioState(None, None)
    if book.get("abs_library_item_id") and config.ABS_TOKEN:
        if not is_valid_abs_id(book.get("abs_library_item_id")):
            return {"action": "noop", "reason": "invalid abs_library_item_id"}
        try:
            a = abs_client.get_progress(book["abs_library_item_id"])
            if a:
                audio = AudioState(a.get("current_time"), a.get("last_update"))
        except Exception as e:
            return {"action": "noop", "reason": f"abs read failed: {e}"}

    decision = reconcile(bmap, kobo, audio)

    # push_to_audio is a persistent write to ABS -> GATED. We return the decision but
    # only actually POST when explicitly enabled + approved.
    if decision["action"] == "push_to_audio":
        import os
        live = os.environ.get("WHISPERSYNC_ALLOW_ABS_WRITE") == "1"
        try:
            abs_client.post_progress(book["abs_library_item_id"],
                                     decision["audio_time"], approved=live)
            decision["pushed"] = True
        except PermissionError as e:
            decision["pushed"] = False
            decision["gated"] = str(e)
    return decision


def _preload():
    # touch registry so data dir/config errors surface at boot
    config.load_books()
