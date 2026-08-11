#!/usr/bin/env python3
"""Install (or remove) the whispersync hook in Calibre-Web's cps/kobo.py.

Usage:
    python3 patches/install_hook.py /path/to/cps/kobo.py
    python3 patches/install_hook.py /path/to/cps/kobo.py --uninstall

The installer is deliberately paranoid: it computes every edit first against
exact anchor lines, refuses to touch the file if any anchor is missing or
ambiguous, writes a timestamped backup next to the target, and syntax-checks
the result (restoring the backup if compilation fails). Run it again after a
Calibre-Web upgrade replaces kobo.py.
"""
import py_compile
import re
import shutil
import sys
import time
from pathlib import Path

MARK_BEGIN = "# --- whispersync hook BEGIN (installed by install_hook.py) ---"
MARK_END = "# --- whispersync hook END ---"
LINE_TAG = "# whispersync-hook"

ANCHOR_FUNC = "def HandleSyncRequest():"
ANCHOR_LOOP = "for book in books:"
ANCHOR_STATE = "kobo_reading_state = get_or_create_reading_state(book.Books.id)"
ANCHOR_CHANGED_RS = "changed_reading_states = ub.session.query(ub.KoboReadingState)"
ANCHOR_STATE_PUT = "ub.session.merge(kobo_reading_state)"

INS_MAPPED = "whispersync_mapped = whispersync_mapped_ids()  # mapped book ids (audio<->ebook)"

INS_FORWARD = """\
# whispersync: if audio is further along than the device, assert the audio spot
if book.Books.id in whispersync_mapped:
    whispersync_forward(book.Books.id, kobo_reading_state,
                        kobo_reading_state.current_bookmark.progress_percent)"""

INS_PREPASS = """\
# whispersync one-press pre-pass: assert forward for mapped books already on the
# device BEFORE the changed-reading-states query below is built, stamped strictly
# above the device's incoming watermark, so a fresh audio position ships in THIS
# sync response instead of the next one. Forward-only; audio->Kobo only.
for _wsid in whispersync_mapped:
    if _wsid in reading_states_in_new_entitlements:
        continue  # already handled in the entitlement loop above
    _wsrs = ub.session.query(ub.KoboReadingState).filter(
        ub.KoboReadingState.user_id == current_user.id,
        ub.KoboReadingState.book_id == _wsid).one_or_none()
    if _wsrs is None or _wsrs.current_bookmark is None:
        continue
    whispersync_forward(_wsid, _wsrs, _wsrs.current_bookmark.progress_percent,
                        floor_ts=sync_token.reading_state_last_modified)
"""

INS_STATE_PUT = """\
# whispersync: the device just pushed its live position. Two forward-only directions:
#   audio->Kobo: if ABS is further, re-assert the audio spot so a live device push
#     cannot drag the reader backward past the audio position.
#   Kobo->ABS: if the device is ahead, push it up to Audiobookshelf (the ABS write
#     is gated inside the whispersync container).
try:
    if request_bookmark and book.id in whispersync_mapped_ids():
        whispersync_forward(book.id, kobo_reading_state,
                            request_bookmark.get("ProgressPercent"))
        whispersync_push_to_abs(book.id, request_bookmark)
except Exception as _ws_e:  # noqa: BLE001 - never break the state PUT
    log.warning("whispersync: state-hook skipped for book %s: %s", book.id, _ws_e)
"""


def die(msg):
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


def hook_block():
    """The hook source: this file's sibling whispersync_kobo_hook.py minus its
    module docstring (which is deployment documentation, not code)."""
    src = (Path(__file__).parent / "whispersync_kobo_hook.py").read_text()
    m = re.match(r'\s*""".*?"""\s*\n', src, flags=re.DOTALL)
    if not m:
        die("could not strip the docstring from whispersync_kobo_hook.py")
    body = src[m.end():]
    return f"\n\n{MARK_BEGIN}\n{body.rstrip()}\n{MARK_END}\n"


def find_one(lines, predicate, what):
    hits = [i for i, l in enumerate(lines) if predicate(i, l)]
    if len(hits) != 1:
        die(f"expected exactly one occurrence of {what}, found {len(hits)}. "
            "This Calibre-Web version may need a manual install (see the "
            "docstring in whispersync_kobo_hook.py).")
    return hits[0]


def install(target):
    text = target.read_text()
    if MARK_BEGIN in text:
        print(f"Already installed in {target} — nothing to do.")
        return
    if "whispersync" in text:
        die("this kobo.py already contains a whispersync hook that this installer "
            "did not add (different version or a manual install). Refusing to "
            "stack a second copy — remove the existing hook first.")

    lines = text.split("\n")
    i_func = find_one(lines, lambda i, l: l.strip() == ANCHOR_FUNC, f"'{ANCHOR_FUNC}'")
    i_loop = find_one(lines, lambda i, l: l.strip() == ANCHOR_LOOP and i > i_func,
                      f"'{ANCHOR_LOOP}' after HandleSyncRequest")
    i_state = find_one(lines, lambda i, l: l.strip() == ANCHOR_STATE, f"'{ANCHOR_STATE}'")
    i_changed = find_one(lines, lambda i, l: l.strip() == ANCHOR_CHANGED_RS,
                         f"'{ANCHOR_CHANGED_RS}'")
    i_put = find_one(lines, lambda i, l: l.strip() == ANCHOR_STATE_PUT,
                     f"'{ANCHOR_STATE_PUT}'")
    if not (i_func < i_loop < i_state < i_changed < i_put):
        die("anchors found out of order; refusing to patch.")

    def indent_of(i):
        return lines[i][:len(lines[i]) - len(lines[i].lstrip())]

    def block_lines(block, indent):
        return [f"{indent}{l}  {LINE_TAG}" if l.strip() else "" for l in block.split("\n")]

    # insert bottom-up so earlier indices stay valid
    lines[i_put:i_put] = block_lines(INS_STATE_PUT, indent_of(i_put))
    lines[i_changed:i_changed] = block_lines(INS_PREPASS, indent_of(i_changed))
    lines[i_state + 1:i_state + 1] = block_lines(INS_FORWARD, indent_of(i_state))
    lines[i_loop:i_loop] = block_lines(INS_MAPPED, indent_of(i_loop))

    backup = target.with_name(target.name + ".bak-whispersync-" + time.strftime("%Y%m%d-%H%M%S"))
    shutil.copy2(target, backup)
    target.write_text("\n".join(lines) + hook_block())

    try:
        py_compile.compile(str(target), doraise=True)
    except py_compile.PyCompileError as e:
        shutil.copy2(backup, target)
        die(f"patched file failed to compile — restored the backup.\n{e}")

    print(f"Installed. Backup: {backup}")
    print("Next steps:")
    print("  1. Ensure the calibre-web container sees this kobo.py (bind mount over cps/kobo.py).")
    print("  2. Set WHISPERSYNC_URL=http://<whispersync-host>:3005 on the calibre-web container.")
    print("  3. Restart calibre-web, press Sync on the Kobo, and watch its log for 'whispersync:' lines.")


def uninstall(target):
    text = target.read_text()
    if MARK_BEGIN not in text and LINE_TAG not in text:
        print(f"Hook not present in {target} — nothing to do.")
        return
    text = re.sub(rf"\n*{re.escape(MARK_BEGIN)}.*?{re.escape(MARK_END)}\n?", "\n",
                  text, flags=re.DOTALL)
    lines = [l for l in text.split("\n") if not l.rstrip().endswith(LINE_TAG)]
    backup = target.with_name(target.name + ".bak-whispersync-" + time.strftime("%Y%m%d-%H%M%S"))
    shutil.copy2(target, backup)
    target.write_text("\n".join(lines))
    py_compile.compile(str(target), doraise=True)
    print(f"Uninstalled. Backup: {backup}")


def main():
    args = [a for a in sys.argv[1:] if a != "--uninstall"]
    if len(args) != 1:
        die(f"usage: {sys.argv[0]} /path/to/cps/kobo.py [--uninstall]")
    target = Path(args[0])
    if not target.is_file():
        die(f"{target} is not a file")
    if "HandleSyncRequest" not in target.read_text():
        die(f"{target} does not look like Calibre-Web's cps/kobo.py (no HandleSyncRequest)")
    if "--uninstall" in sys.argv:
        uninstall(target)
    else:
        install(target)


if __name__ == "__main__":
    main()
