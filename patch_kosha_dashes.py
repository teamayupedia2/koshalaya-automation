#!/usr/bin/env python3
"""
patch_kosha_dashes.py   (run in the root of the koshalaya-automation repo; --dry-run to only look)

Fixes dash entries ("–त्राणक" under the main headword "अङ्गुलि") when drafts are rebuilt from the saved pages.
Before: a headword printed as "(-गुप्ता)" (dash behind a bracket) was not seen as a dash entry, so it became the word "गुप्ता"
        ("adds to an existing term") instead of  main headword + part  (अङ्गुलिगुप्ता); a dash entry with no known main headword
        became a wrong one-word draft.
After : a dash is found behind "(" and spaces too (in the headword, the printed form or the printed text);
        main headword + part are joined into ONE word; a dash entry whose main headword is unknown is skipped, never made a wrong draft.
Safe to run twice. Backup: job/kosha_pages.py.bak
"""
import re, shutil, sys
from pathlib import Path

DRY = "--dry-run" in sys.argv
KP = Path("job/kosha_pages.py")

NEW = r'''def _lead_dash(s):
    """True if the text starts with a dash, also behind a bracket / spaces:  '–राजि', '(-गुप्ता)', ' - दाह'."""
    t = re.sub(r"^[\s(\[]+", "", kz.nfc(s))
    return bool(t) and t[0] in DASHES


def _strip_dash(s):
    t = re.sub(r"^[\s(\[]*[\u2013\u2014\-]+\s*", "", kz.nfc(s))
    return re.sub(r"[\s)\]]+$", "", t).strip()


def upgrade_entries(pages, main0=""):
    """Pages read before the fields sub / main_headword existed: find the dash entries from the printed text (a line starting with a dash
    hangs under the main headword above it). Returns (main headword at the end, whether anything changed)."""
    main, changed = main0, False
    for d in pages:
        for e in d.get("entries") or []:
            if not isinstance(e, dict):
                continue
            if "sub" in e or "main_headword" in e:
                if isinstance(e.get("main_headword"), str) and e["main_headword"].strip():
                    main = kz.nfc(e["main_headword"])
                continue
            hw = kz.nfc(e.get("headword"))
            if e.get("continued") and not hw:
                continue
            sub = _lead_dash(e.get("raw")) or _lead_dash(hw) or _lead_dash(e.get("printed"))
            tail = _strip_dash(hw) if _lead_dash(hw) else hw
            e["sub"], e["printed"] = sub, ("\u2013" if sub else "") + tail
            if sub:
                if main and tail:
                    if not _plain(tail).startswith(_plain(main)):
                        e["headword"] = _plain(main) + _plain(tail)
                    else:
                        e["headword"] = tail
                    e["main_headword"] = main
                else:
                    e["headword"] = ""          # a dash entry whose main headword is not known: skipped, not made a wrong word
                    e["main_headword"] = main
            else:
                e["headword"] = tail
                main = _headword2({"headword": tail})[0] or main
                e["main_headword"] = main
            changed = True
    return main, changed


'''

def main():
    if not KP.exists():
        sys.exit("Run this in the root of the koshalaya-automation repo (job/kosha_pages.py not found).")
    raw = KP.read_text(encoding="utf-8")
    nl = "\r\n" if "\r\n" in raw else "\n"
    t = raw.replace("\r\n", "\n")
    if "def _lead_dash(" in t:
        print("job/kosha_pages.py: already patched")
        return
    a, b = t.find("def upgrade_entries("), t.find("def store_pages(")
    if a < 0 or b < a or "DASHES" not in t:
        sys.exit("job/kosha_pages.py: upgrade_entries not found; run patch_kosha_pages.py first.")
    t = t[:a] + NEW + t[b:]
    if not DRY:
        shutil.copyfile(KP, str(KP) + ".bak")
        KP.write_text(t.replace("\n", nl), encoding="utf-8", newline="")
    print(f"job/kosha_pages.py: {'would patch' if DRY else 'patched'}")


if __name__ == "__main__":
    main()
