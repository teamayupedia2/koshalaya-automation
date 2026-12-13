#!/usr/bin/env python3
"""
patch_kosha_models.py - lets the kosha page reader use its OWN list of fallback models (KOSHA_FALLBACK_MODELS), so image/chat/weak models in
GEMINI_FALLBACK_MODELS are not used to read scanned pages (a weak model that answers "0 entries" for a page that has entries would lose that page).

Run in the koshalaya-automation repo root:   python patch_kosha_models.py        (--dry-run to only look)
Safe to run twice. Backups: <file>.bak.   Afterwards edit KOSHA_FALLBACK_MODELS in job/settings.env to the models you trust for reading pages.
"""
import shutil
import sys
from pathlib import Path

OLD = '[m.strip() for m in kz.E("GEMINI_FALLBACK_MODELS").split(",") if m.strip()]'
NEW = '[m.strip() for m in (kz.E("KOSHA_FALLBACK_MODELS") or kz.E("GEMINI_FALLBACK_MODELS")).split(",") if m.strip()]'
BLOCK = """
# Page reading (job/kosha_pages.py) tries KOSHA_MODEL first, then these, in this order. Use only models that read images of
# printed Devanagari well: a weak model that returns "0 entries" for a page that has entries would lose that page for good.
# Empty = use GEMINI_FALLBACK_MODELS.
KOSHA_FALLBACK_MODELS=gemini-3.8-flash,gemini-3.7-flash,gemini-3.6-flash,gemini-3.5-flash
"""


def edit(rel, fn, dry):
    p = Path(rel)
    if not p.exists():
        print(f"{rel}: not found (run from the repo root)")
        return
    raw = p.read_text(encoding="utf-8")
    nl = "\r\n" if "\r\n" in raw else "\n"
    new = fn(raw.replace("\r\n", "\n"))
    if new is None:
        print(f"{rel}: nothing to change")
        return
    if not dry:
        shutil.copyfile(p, str(p) + ".bak")
        p.write_text(new.replace("\n", nl), encoding="utf-8", newline="")
    print(f"{rel}: {'would patch' if dry else 'patched'}")


def kosha(t):
    if NEW in t or t.count(OLD) != 1:
        return None
    return t.replace(OLD, NEW)


def settings(t):
    return None if "KOSHA_FALLBACK_MODELS" in t else t.rstrip("\n") + "\n" + BLOCK


if __name__ == "__main__":
    dry = "--dry-run" in sys.argv
    edit("job/kosha_pages.py", kosha, dry)
    edit("job/settings.env", settings, dry)
