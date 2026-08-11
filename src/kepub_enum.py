"""kepub koboSpan enumerator.

The Kobo firmware (and Calibre-Web's kobo_bookmark) locates a reading position as
(content-doc path, koboSpan id) e.g. ("OEBPS/xhtml/09_Chapter_2_Like_Distan.xhtml",
"kobo.15.1"). Kobo-ified epubs (.kepub) already carry these spans:

    <span class="koboSpan" id="kobo.15.1">...sentence text...</span>

This module reads the .kepub zip, follows the OPF spine, and produces — per spine
content document, in reading order — the ordered list of (koboSpan id, text) pairs
plus character offsets. Those ids are the EXACT ids the Kobo reading-state uses, so
no guessing: what we emit is what the device reports.
"""
import re
import sys
import zipfile
from dataclasses import dataclass, field, asdict

from lxml import etree
from bs4 import BeautifulSoup

OPF_NS = {
    "opf": "http://www.idpf.org/2007/opf",
    "container": "urn:oasis:names:tc:opendocument:xmlns:container",
}
_WS = re.compile(r"\s+")


def _norm(text: str) -> str:
    return _WS.sub(" ", text).strip()


@dataclass
class Fragment:
    id: str
    text: str
    char_start: int
    char_end: int


@dataclass
class SpineDoc:
    href: str                 # zip path, e.g. OEBPS/xhtml/08_Chapter_1_Hadrian.xhtml
    spine_index: int
    fragments: list = field(default_factory=list)
    text: str = ""
    char_len: int = 0

    def to_dict(self):
        d = asdict(self)
        return d


def _opf_path(zf: zipfile.ZipFile) -> str:
    root = etree.fromstring(zf.read("META-INF/container.xml"))
    rf = root.find(".//container:rootfile", OPF_NS)
    return rf.get("full-path")


def _spine_hrefs(zf: zipfile.ZipFile, opf_path: str) -> list:
    """Return ordered list of (spine_index, zip_path) for xhtml content docs."""
    opf = etree.fromstring(zf.read(opf_path))
    opf_dir = opf_path.rsplit("/", 1)[0] if "/" in opf_path else ""

    # manifest: id -> href (+ media-type)
    manifest = {}
    for item in opf.findall(".//opf:manifest/opf:item", OPF_NS):
        manifest[item.get("id")] = (item.get("href"), item.get("media-type", ""))

    ordered = []
    idx = 0
    for itemref in opf.findall(".//opf:spine/opf:itemref", OPF_NS):
        idref = itemref.get("idref")
        if idref not in manifest:
            continue
        href, mtype = manifest[idref]
        # skip non-content (nav, ncx) — only xhtml docs carry koboSpans
        if "xhtml" not in mtype and not href.lower().endswith((".xhtml", ".html")):
            continue
        zip_path = f"{opf_dir}/{href}" if opf_dir else href
        # collapse ../ etc. defensively
        parts = []
        for seg in zip_path.split("/"):
            if seg == "..":
                if parts:
                    parts.pop()
            elif seg not in ("", "."):
                parts.append(seg)
        ordered.append((idx, "/".join(parts)))
        idx += 1
    return ordered


def enumerate_spans(zf: zipfile.ZipFile, zip_path: str, spine_index: int) -> SpineDoc:
    raw = zf.read(zip_path)
    soup = BeautifulSoup(raw, "lxml-xml")
    if not soup.find("span", class_="koboSpan"):
        # some kepubs use html not xml declaration; retry with html parser
        soup = BeautifulSoup(raw, "lxml")

    doc = SpineDoc(href=zip_path, spine_index=spine_index)
    offset = 0
    pieces = []
    for span in soup.find_all("span", class_="koboSpan"):
        span_id = span.get("id", "")
        if not span_id.startswith("kobo."):
            continue
        text = _norm(span.get_text(" ", strip=True))
        if not text:
            # empty koboSpan (image-only etc.) — keep id with zero-length text so the
            # locator space stays complete, but don't advance meaningful offset
            doc.fragments.append(Fragment(span_id, "", offset, offset))
            continue
        start = offset
        pieces.append(text)
        offset += len(text) + 1  # +1 for the joining space
        end = offset - 1
        doc.fragments.append(Fragment(span_id, text, start, end))
    doc.text = " ".join(pieces)
    doc.char_len = len(doc.text)
    return doc


def enumerate_kepub(kepub_path: str) -> list:
    """Return ordered list[SpineDoc] for every content doc in the spine."""
    with zipfile.ZipFile(kepub_path) as zf:
        opf_path = _opf_path(zf)
        docs = []
        for spine_index, zip_path in _spine_hrefs(zf, opf_path):
            docs.append(enumerate_spans(zf, zip_path, spine_index))
    return docs


def _cli():
    import json
    kepub = sys.argv[1]
    docs = enumerate_kepub(kepub)
    summary = []
    for d in docs:
        nonempty = [f for f in d.fragments if f.text]
        summary.append({
            "spine_index": d.spine_index,
            "href": d.href,
            "n_spans": len(d.fragments),
            "n_text_spans": len(nonempty),
            "char_len": d.char_len,
            "first_span": d.fragments[0].id if d.fragments else None,
            "first_text": (nonempty[0].text[:80] if nonempty else ""),
        })
    print(json.dumps(summary, indent=2))
    print(f"\nTOTAL spine docs: {len(docs)}", file=sys.stderr)


if __name__ == "__main__":
    _cli()
