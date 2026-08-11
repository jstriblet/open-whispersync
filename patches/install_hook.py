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
    if not (i_func < i_loop < i_state):
        die("anchors found out of order; refusing to patch.")

    loop_indent = lines[i_loop][:len(lines[i_loop]) - len(lines[i_loop].lstrip())]
    state_indent = lines[i_state][:len(lines[i_state]) - len(lines[i_state].lstrip())]

    lines.insert(i_state + 1, f"{state_indent}if book.Books.id in whispersync_mapped:  {LINE_TAG}")
    lines.insert(i_state + 2, f"{state_indent}    whispersync_reconcile(book.Books.id, kobo_reading_state)  {LINE_TAG}")
    lines.insert(i_loop, f"{loop_indent}whispersync_mapped = _whispersync_mapped_ids()  {LINE_TAG}")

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
    if "whispersync_reconcile" not in text:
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
