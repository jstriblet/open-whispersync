"""Split the single-file audiobook mp3 into per-chapter segments.

Authoritative source of chapter boundaries is the Audiobookshelf chapter list
(chapters[].start / .end, in seconds). The on-disk .cue is only a fallback and is
NOT used unless ABS chapters are unavailable.

Segments are stream-copied (no re-encode) for speed and disk economy; aeneas does its
own ffmpeg conversion to wav at align time, so mp3 segments are fine. Each chapter's
absolute audio_start is preserved so per-fragment timestamps can be offset back onto
the whole-book timeline in build_map.
"""
import json
import subprocess
import sys
from pathlib import Path


def _run(cmd):
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"cmd failed ({p.returncode}): {' '.join(cmd)}\n{p.stderr[-2000:]}")
    return p


def abs_chapters(abs_item_json: str) -> list:
    d = json.loads(Path(abs_item_json).read_text())
    ch = d["media"]["chapters"]
    return [{"index": i, "start": float(c["start"]), "end": float(c["end"]),
             "title": c.get("title", f"Chapter {i+1}")} for i, c in enumerate(ch)]


def cue_chapters_fallback(cue_path: str, total_duration: float) -> list:
    """Fallback only. Parse MM:SS:FF INDEX lines from a .cue into chapter starts."""
    starts, titles = [], []
    cur_title = None
    for line in Path(cue_path).read_text(errors="replace").splitlines():
        s = line.strip()
        if s.startswith("TITLE "):
            cur_title = s.split('"')[1] if '"' in s else s[6:].strip()
        elif s.startswith("INDEX 01"):
            msf = s.split()[-1]
            m, sec, fr = (msf.split(":") + ["0", "0", "0"])[:3]
            starts.append(int(m) * 60 + int(sec) + int(fr) / 75.0)
            titles.append(cur_title or f"Chapter {len(starts)}")
    chapters = []
    for i, st in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else total_duration
        chapters.append({"index": i, "start": st, "end": end, "title": titles[i]})
    return chapters


def split(audio_path: str, chapters: list, out_dir: str) -> list:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    result = []
    for c in chapters:
        seg_path = out / f"ch_{c['index']:03d}.mp3"
        dur = c["end"] - c["start"]
        # -ss before -i: fast+accurate input seek; -t duration; stream copy.
        _run([
            "ffmpeg", "-y", "-ss", f"{c['start']:.3f}", "-i", audio_path,
            "-t", f"{dur:.3f}", "-map", "0:a", "-c", "copy", str(seg_path),
        ])
        result.append({**c, "dur": dur, "path": str(seg_path)})
    return result


def _cli():
    audio_path, abs_item_json, out_dir = sys.argv[1], sys.argv[2], sys.argv[3]
    chapters = abs_chapters(abs_item_json)
    segs = split(audio_path, chapters, out_dir)
    print(json.dumps([{k: s[k] for k in ("index", "start", "end", "dur", "title", "path")}
                      for s in segs], indent=2))
    print(f"\nSPLIT {len(segs)} chapters into {out_dir}", file=sys.stderr)


if __name__ == "__main__":
    _cli()
