"""One-time (per book) alignment-map build job.

Run detached inside the whispersync container:

    python -m src.build_map 129

Writes progress to data/work/build-<id>.status.json + build-<id>.log (the web UI tails
these) and the finished map to data/maps/<id>.json. Touches NO persistent state outside
data/ — no app.db, no Audiobookshelf. Safe to run in the background.
"""
import json
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

from . import config
from .validate import confine_path
from .kepub_enum import enumerate_kepub
from .chapter_map import build_mapping
from .audio_split import abs_chapters, split
from .align import align_chapter


def _now():
    return datetime.now(timezone.utc).isoformat()


class Job:
    def __init__(self, book_id):
        self.book_id = str(book_id)
        self.status_path = config.WORK_DIR / f"build-{self.book_id}.status.json"
        self.log_path = config.WORK_DIR / f"build-{self.book_id}.log"
        self.state = {
            "book_id": self.book_id, "state": "queued", "phase": "init",
            "chapters_total": 0, "chapters_done": 0, "current": None,
            "started_at": _now(), "updated_at": _now(), "error": None,
            "map_path": None, "evidence": None,
        }

    def log(self, msg):
        line = f"[{_now()}] {msg}"
        with self.log_path.open("a") as f:
            f.write(line + "\n")
        print(line, flush=True)

    def set(self, **kw):
        self.state.update(kw)
        self.state["updated_at"] = _now()
        tmp = self.status_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.state, indent=2))
        tmp.replace(self.status_path)

    def run(self):
        try:
            self._run()
        except Exception as e:
            self.log("FATAL: " + repr(e))
            self.log(traceback.format_exc())
            self.set(state="failed", error=str(e))
            raise

    def _run(self):
        book = config.get_book(self.book_id)
        if not book:
            raise RuntimeError(f"book {self.book_id} not in registry")
        self.set(state="running", phase="enumerate")
        self.log(f"Building map for book {self.book_id}: {book.get('title')}")

        # VELNAR security report: never open a registry path outside the roots.
        kepub_path = str(confine_path(book.get("kepub_path"), (config.MEDIA_ROOT,),
                                      "kepub_path"))
        audio_path = str(confine_path(book.get("audio_path"), (config.MEDIA_ROOT,),
                                      "audio_path"))
        abs_item_json = str(confine_path(book.get("abs_item_json") or str(
            config.WORK_DIR / f"abs_item_{self.book_id}.json"),
            (config.WORK_DIR, config.MEDIA_ROOT), "abs_item_json"))

        # 1. enumerate koboSpans
        self.log(f"Enumerating koboSpans from {kepub_path}")
        spine_docs = enumerate_kepub(kepub_path)
        by_href = {d.href: d for d in spine_docs}
        total_chars = sum(d.char_len for d in spine_docs) or 1
        self.log(f"spine docs={len(spine_docs)} total_chars={total_chars}")

        # 2. audio chapters (ABS authoritative)
        chapters = abs_chapters(abs_item_json)
        for c in chapters:
            c["dur"] = c["end"] - c["start"]

        # 3. chapter mapping + evidence
        self.set(phase="mapping")
        mapping, evidence = build_mapping(spine_docs, chapters)
        (config.WORK_DIR / f"build-{self.book_id}.evidence.json").write_text(
            json.dumps({"mapping": mapping, "evidence": evidence}, indent=2))
        self.set(evidence=evidence)
        self.log(f"Chapter map: {evidence['mapped_count']} pairs, "
                 f"cps_mean={evidence['chars_per_sec_mean']} "
                 f"cv={evidence['chars_per_sec_cv']} verdict={evidence['verdict']}")
        self.log(f"Unmapped audio: {evidence['unmapped_audio_indices']}  "
                 f"outliers: {evidence['outliers']}")
        if evidence["verdict"] == "SUSPECT":
            raise RuntimeError(
                f"chapter mapping SUSPECT (cv={evidence['chars_per_sec_cv']}); "
                "refusing to align. Inspect evidence json.")

        # cumulative chars before each doc, in spine order (for whole-book percent)
        cum = {}
        running = 0
        for d in spine_docs:
            cum[d.href] = running
            running += d.char_len

        # 4. split audio for mapped chapters
        self.set(phase="splitting", chapters_total=len(mapping))
        self.log(f"Splitting {len(mapping)} chapter audio segments")
        seg_out = config.AUDIO_CHAPTERS_DIR / self.book_id
        segs = split(audio_path, [{"index": m["audio_index"], "start": m["audio_start"],
                                   "end": m["audio_end"], "title": m["audio_title"]}
                                  for m in mapping], str(seg_out))
        seg_by_idx = {s["index"]: s["path"] for s in segs}

        # 5. per-chapter alignment
        self.set(phase="aligning")
        fragments_out = []
        failures = []
        for i, m in enumerate(mapping):
            doc = by_href[m["doc_href"]]
            self.set(chapters_done=i, current=f"ch{m['audio_index']+1} {m['doc_href']}")
            self.log(f"[{i+1}/{len(mapping)}] align audio ch{m['audio_index']+1} "
                     f"-> {m['doc_href']}")
            text_frags = [(f.id, f.text) for f in doc.fragments if f.text]
            seg_path = seg_by_idx[m["audio_index"]]
            try:
                aligned = align_chapter(seg_path, text_frags)
            except Exception as e:
                self.log(f"  ALIGN FAILED ch{m['audio_index']+1}: {e!r}")
                failures.append({"audio_index": m["audio_index"], "error": str(e)})
                continue
            atimes = {a["id"]: a for a in aligned}
            offset = m["audio_start"]
            prev_end = offset
            frag_meta = {f.id: f for f in doc.fragments if f.text}
            for fid, _t in text_frags:
                f = frag_meta[fid]
                a = atimes.get(fid)
                if a:
                    astart = offset + a["begin"]
                    aend = offset + a["end"]
                else:  # aeneas dropped it: pin to prior end (never move backward)
                    astart = prev_end
                    aend = prev_end
                prev_end = aend
                fragments_out.append({
                    "audio_start": round(astart, 3),
                    "audio_end": round(aend, 3),
                    "location_source": m["doc_href"],
                    "location_value": fid,
                    "chapter_percent": round(f.char_start / (doc.char_len or 1) * 100, 3),
                    "book_percent": round(
                        (cum[m["doc_href"]] + f.char_start) / total_chars * 100, 3),
                })

        fragments_out.sort(key=lambda x: x["audio_start"])

        # 6. assemble map
        self.set(phase="assemble")
        out = {
            "calibre_book_id": int(self.book_id) if self.book_id.isdigit() else self.book_id,
            "abs_library_item_id": book.get("abs_library_item_id"),
            "abs_media_id": book.get("abs_media_id"),
            "audio_duration": chapters[-1]["end"] if chapters else None,
            "built_at": _now(),
            "evidence": evidence,
            "align_failures": failures,
            "fragments": fragments_out,
        }
        map_path = config.MAPS_DIR / f"{self.book_id}.json"
        tmp = map_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(out, indent=2))
        tmp.replace(map_path)
        self.log(f"Wrote {map_path} with {len(fragments_out)} fragments "
                 f"({len(failures)} chapter failures)")
        self.set(state="done" if not failures else "done_with_failures",
                 phase="complete", chapters_done=len(mapping),
                 current=None, map_path=str(map_path))


def main():
    book_id = sys.argv[1] if len(sys.argv) > 1 else "129"
    Job(book_id).run()


if __name__ == "__main__":
    main()
