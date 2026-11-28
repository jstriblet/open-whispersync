"""Regression tests for the VELNAR security report: ABS id injection into token-bearing
ABS URLs, and registry paths escaping the media / work roots."""
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

_TMP = tempfile.mkdtemp(prefix="ws-test-")
os.environ["DATA_DIR"] = str(Path(_TMP) / "data")
os.environ["MEDIA_ROOT"] = str(Path(_TMP) / "media")
os.environ["ABS_URL"] = "http://abs.test:13378"
os.environ["ABS_TOKEN"] = "secret-token"
Path(os.environ["MEDIA_ROOT"]).mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from src import abs_client, config, service  # noqa: E402

LEGIT_ID = "65e88fc2-7d59-49c3-8512-3890e77cc474"
BAD_IDS = ["../../api/me", "..%2F..%2Fapi%2Fme", "a/b", "a?x=1", "a#b", "",
           "x" * 65, "li_ok\n", "a b", "%2e%2e"]


class _Resp:
    def __init__(self, status=200, payload=None):
        self.status_code = status
        self._p = payload or {}

    def raise_for_status(self):
        pass

    def json(self):
        return self._p


@pytest.fixture
def calls(monkeypatch):
    seen = []

    def fake(method):
        def _f(url, **kw):
            seen.append((method, url))
            return _Resp(200, {"currentTime": 123.0, "lastUpdate": 1000})
        return _f

    monkeypatch.setattr(abs_client.requests, "get", fake("GET"))
    monkeypatch.setattr(abs_client.requests, "patch", fake("PATCH"))
    return seen


@pytest.fixture
def client():
    config.save_books({})
    return TestClient(service.app)


# ---- abs_client ----
@pytest.mark.parametrize("bad", BAD_IDS + [None, 5])
def test_get_progress_rejects_bad_id(calls, bad):
    with pytest.raises(ValueError):
        abs_client.get_progress(bad)
    assert calls == []


@pytest.mark.parametrize("bad", BAD_IDS)
def test_post_progress_rejects_bad_id_even_when_enabled(calls, monkeypatch, bad):
    monkeypatch.setenv("WHISPERSYNC_ALLOW_ABS_WRITE", "1")
    with pytest.raises(ValueError):
        abs_client.post_progress(bad, 1.0, approved=True)
    assert calls == []


def test_legit_id_url_stays_under_progress(calls, monkeypatch):
    out = abs_client.get_progress(LEGIT_ID)
    assert out["current_time"] == 123.0
    monkeypatch.setenv("WHISPERSYNC_ALLOW_ABS_WRITE", "1")
    abs_client.post_progress("li_abc-123", 5.0, approved=True)
    assert calls == [
        ("GET", f"http://abs.test:13378/api/me/progress/{LEGIT_ID}"),
        ("PATCH", "http://abs.test:13378/api/me/progress/li_abc-123"),
    ]


# ---- POST /api/books ----
@pytest.mark.parametrize("field", ["abs_library_item_id", "abs_media_id"])
def test_post_rejects_traversal_id(client, field):
    r = client.post("/api/books", json={"calibre_book_id": 7, field: "../../api/me"})
    assert r.status_code == 400
    assert config.load_books() == {}          # nothing stored


@pytest.mark.parametrize("field,value", [
    ("kepub_path", "/etc/passwd"),
    ("audio_path", "{media}/../../etc/passwd"),
    ("abs_item_json", "/app/.env"),
    ("kepub_path", "relative/../../x"),
])
def test_post_rejects_path_escape(client, field, value):
    value = value.format(media=config.MEDIA_ROOT)
    r = client.post("/api/books", json={"calibre_book_id": 7, field: value})
    assert r.status_code == 400
    assert config.load_books() == {}


def test_post_rejects_symlink_escape(client):
    link = Path(config.MEDIA_ROOT) / "evil"
    if not link.exists():
        link.symlink_to("/etc")
    r = client.post("/api/books", json={"calibre_book_id": 7,
                                        "kepub_path": str(link / "passwd")})
    assert r.status_code == 400


def test_post_accepts_legit_book(client):
    body = {"calibre_book_id": 129, "abs_library_item_id": LEGIT_ID,
            "abs_media_id": "309d3037-1e2a-466c-9713-8363b38f58c0",
            "kepub_path": str(Path(config.MEDIA_ROOT) / "books" / "a.kepub"),
            "audio_path": str(Path(config.MEDIA_ROOT) / "audiobooks" / "a.mp3"),
            "abs_item_json": str(config.WORK_DIR / "abs_item_129.json")}
    r = client.post("/api/books", json=body)
    assert r.status_code == 200
    assert config.get_book("129")["abs_library_item_id"] == LEGIT_ID


# ---- already-stored bad rows fail safely, never reach ABS ----
def _store_bad_row():
    config.save_books({"9": {"calibre_book_id": 9,
                             "abs_library_item_id": "../../api/me"}})


def test_sync_state_bad_stored_row_does_not_call_abs(client, calls, monkeypatch):
    monkeypatch.setattr(service.calibre_db, "get_kobo_state", lambda b: None)
    _store_bad_row()
    r = client.get("/api/books/9/sync-state")
    assert r.status_code == 200
    assert "error" in r.json()["audio"]
    assert "secret-token" not in r.text
    assert calls == []


def test_position_push_sync_bad_stored_row(client, calls, monkeypatch):
    _store_bad_row()
    monkeypatch.setattr(service.mapstore, "load_map", lambda b: object())
    assert client.get("/position/9").status_code == 400
    assert client.post("/push-to-abs/9", json={}).status_code == 400
    r = client.post("/sync/9", json={"kobo": {"location_value": "x"}})
    assert r.json()["action"] == "noop"
    assert calls == []


# ---- map builder refuses paths outside the roots ----
def test_build_map_refuses_escaping_paths():
    build_map = pytest.importorskip("src.build_map")
    config.save_books({"5": {"kepub_path": "/etc/passwd",
                             "audio_path": "/etc/passwd"}})
    with pytest.raises(ValueError):
        build_map.Job("5")._run()
