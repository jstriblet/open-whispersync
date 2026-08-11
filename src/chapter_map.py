"""Map audio chapters (ABS markers) to ebook spine content docs, with an evidence
spot-check BEFORE any alignment runs.

We never assume the off-by-one direction. We enumerate every contiguous offset of the
audio-chapter run against the ebook chapter-doc run and pick the alignment whose
chars-per-second is most consistent (lowest coefficient of variation). Real narration
runs ~14-15 chars/sec very steadily, so the correct alignment stands out sharply
(Empire: CV 0.04 correct vs 0.90 for the wrong offset). Leftover audio chapters at the
head/tail (e.g. an audiobook-only outro) are recorded as unmapped rather than forced
onto a doc.
"""
import re
import statistics as st

CHAPTER_FN = re.compile(r"\d+_Chapter_", re.I)


def is_chapter_doc(href: str) -> bool:
    return bool(CHAPTER_FN.search(href.split("/")[-1]))


def _cv(pairs):
    """pairs: list[(audio_dur, char_len)] -> coefficient of variation of chars/sec."""
    rates = [c / d for d, c in pairs if d > 0 and c > 0]
    if len(rates) < 2:
        return float("inf"), 0.0
    m = st.mean(rates)
    return (st.pstdev(rates) / m if m else float("inf")), m


def build_mapping(spine_docs, audio_chapters):
    """spine_docs: ordered list[SpineDoc]; audio_chapters: ordered list of dicts with
    'index','start','end','dur','title'. Returns (mapping, evidence)."""
    chapter_docs = [d for d in spine_docs if is_chapter_doc(d.href)]
    n_audio = len(audio_chapters)
    n_docs = len(chapter_docs)

    doc_chars = [d.char_len for d in chapter_docs]
    audio_durs = [c["dur"] for c in audio_chapters]

    # Slide the shorter run over the longer; pick offset with best (lowest) CV.
    best = None  # (cv, mean_cps, audio_offset, doc_offset, count)
    span = min(n_audio, n_docs)
    if n_audio >= n_docs:
        for off in range(0, n_audio - n_docs + 1):
            pairs = list(zip(audio_durs[off:off + n_docs], doc_chars))
            cv, m = _cv(pairs)
            cand = (cv, m, off, 0, n_docs)
            if best is None or cand[0] < best[0]:
                best = cand
    else:
        for off in range(0, n_docs - n_audio + 1):
            pairs = list(zip(audio_durs, doc_chars[off:off + n_audio]))
            cv, m = _cv(pairs)
            cand = (cv, m, 0, off, n_audio)
            if best is None or cand[0] < best[0]:
                best = cand

    cv, mean_cps, a_off, d_off, count = best

    mapping = []
    per_chapter = []
    rates = []
    for k in range(count):
        ac = audio_chapters[a_off + k]
        doc = chapter_docs[d_off + k]
        cps = doc.char_len / ac["dur"] if ac["dur"] else 0.0
        rates.append(cps)
        mapping.append({
            "audio_index": ac["index"],
            "audio_start": ac["start"],
            "audio_end": ac["end"],
            "audio_dur": ac["dur"],
            "audio_title": ac["title"],
            "doc_href": doc.href,
            "doc_spine_index": doc.spine_index,
            "doc_char_len": doc.char_len,
            "doc_n_fragments": len([f for f in doc.fragments if f.text]),
        })

    sd = st.pstdev(rates) if len(rates) > 1 else 0.0
    outliers = []
    for m in mapping:
        cps = m["doc_char_len"] / m["audio_dur"] if m["audio_dur"] else 0.0
        z = (cps - mean_cps) / sd if sd else 0.0
        m["chars_per_sec"] = round(cps, 2)
        m["cps_z"] = round(z, 2)
        if abs(z) > 2.5:
            outliers.append({"audio_index": m["audio_index"], "doc_href": m["doc_href"],
                             "chars_per_sec": m["chars_per_sec"], "z": m["cps_z"]})

    unmapped_audio = ([a["index"] for a in audio_chapters[:a_off]] +
                      [a["index"] for a in audio_chapters[a_off + count:]])
    unmapped_docs = ([d.href for d in chapter_docs[:d_off]] +
                     [d.href for d in chapter_docs[d_off + count:]])

    evidence = {
        "n_audio_chapters": n_audio,
        "n_ebook_chapter_docs": n_docs,
        "chosen_audio_offset": a_off,
        "chosen_doc_offset": d_off,
        "mapped_count": count,
        "chars_per_sec_mean": round(mean_cps, 2),
        "chars_per_sec_cv": round(cv, 4),
        "verdict": "STRONG" if cv < 0.10 else ("WEAK" if cv < 0.25 else "SUSPECT"),
        "outliers": outliers,
        "unmapped_audio_indices": unmapped_audio,
        "unmapped_doc_hrefs": unmapped_docs,
    }
    return mapping, evidence
