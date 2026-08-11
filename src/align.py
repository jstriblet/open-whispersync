"""Per-chapter forced alignment with aeneas.

For one chapter we feed aeneas (a) the chapter's audio segment and (b) the ordered
koboSpan fragment texts (one "id|text" line each, aeneas "parsed" format). aeneas
synthesizes the text with espeak, runs MFCC + DTW against the real narration, and
returns a begin/end time (segment-local seconds) for every fragment id. No ASR.

Times are segment-local; build_map offsets them by the chapter's absolute audio_start.
"""
import tempfile
from pathlib import Path


def _write_parsed_text(fragments, path):
    """fragments: list[(id, text)] with non-empty text. aeneas parsed format: id|text."""
    lines = []
    for fid, text in fragments:
        clean = text.replace("|", "/").replace("\n", " ").replace("\r", " ").strip()
        lines.append(f"{fid}|{clean}")
    Path(path).write_text("\n".join(lines), encoding="utf-8")


def align_chapter(seg_audio_path, fragments, language="eng"):
    """Return list of {'id','begin','end'} in segment-local seconds for fragments that
    have text. fragments: list[(id, text)]."""
    # aeneas imports are heavy; keep them local so non-align code paths stay light.
    from aeneas.executetask import ExecuteTask
    from aeneas.task import Task

    text_frags = [(fid, t) for fid, t in fragments if t and t.strip()]
    if not text_frags:
        return []

    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as tf:
        text_path = tf.name
    _write_parsed_text(text_frags, text_path)

    config = "task_language=%s|is_text_type=parsed|os_task_file_format=json" % language
    task = Task(config_string=config)
    task.audio_file_path_absolute = str(seg_audio_path)
    task.text_file_path_absolute = text_path
    ExecuteTask(task).execute()

    out = []
    for frag in task.sync_map_leaves():
        if frag.identifier is None:
            continue
        out.append({
            "id": frag.identifier,
            "begin": float(frag.begin),
            "end": float(frag.end),
        })
    return out
