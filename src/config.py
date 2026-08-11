"""Shared config, paths, and the per-book registry for whispersync.

Paths are container-relative. Host media is bind-mounted at MEDIA_ROOT; the
Calibre-Web app.db is bind-mounted (read-only during the build phase) at CALIBRE_DB.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent          # /app
DATA_DIR = Path(os.environ.get("DATA_DIR", APP_DIR / "data"))
MAPS_DIR = DATA_DIR / "maps"
WORK_DIR = DATA_DIR / "work"
AUDIO_CHAPTERS_DIR = DATA_DIR / "audio_chapters"
BOOKS_REGISTRY = DATA_DIR / "books.json"

MEDIA_ROOT = Path(os.environ.get("MEDIA_ROOT", "/media"))
CALIBRE_DB = os.environ.get("CALIBRE_DB", "/calibre/app.db")

ABS_URL = os.environ.get("ABS_URL", "http://YOUR-SERVER-IP:13378").rstrip("/")
ABS_TOKEN = os.environ.get("ABS_TOKEN", "")

# Kobo reading-state is scoped to a single Calibre-Web user (see app.db user table).
KOBO_USER_ID = int(os.environ.get("KOBO_USER_ID", "3"))

for d in (MAPS_DIR, WORK_DIR, AUDIO_CHAPTERS_DIR):
    d.mkdir(parents=True, exist_ok=True)


def load_books() -> dict:
    if BOOKS_REGISTRY.exists():
        return json.loads(BOOKS_REGISTRY.read_text())
    return {}


def save_books(books: dict) -> None:
    tmp = BOOKS_REGISTRY.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(books, indent=2))
    tmp.replace(BOOKS_REGISTRY)


def get_book(book_id) -> dict | None:
    return load_books().get(str(book_id))


def upsert_book(book_id, entry: dict) -> dict:
    books = load_books()
    books[str(book_id)] = {**books.get(str(book_id), {}), **entry}
    save_books(books)
    return books[str(book_id)]
