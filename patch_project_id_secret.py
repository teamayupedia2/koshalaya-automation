#!/usr/bin/env python3
"""
patch_project_id_secret.py - the two workflows read KOSHALAYA_PROJECT_ID (and SAMHITALAY_PROJECT_ID) from GitHub *Variables*.
This lets them also read it from *Secrets* (where you saved it), so either place works.

Run in the koshalaya-automation repo root:   python patch_project_id_secret.py        (--dry-run to only look)
Safe to run twice. Backups: <file>.bak
"""
import shutil
import sys
from pathlib import Path

FILES = [".github/workflows/glossary.yml", ".github/workflows/kosha-import.yml"]
NAMES = ["KOSHALAYA_PROJECT_ID", "SAMHITALAY_PROJECT_ID"]


def main():
    dry = "--dry-run" in sys.argv
    for rel in FILES:
        p = Path(rel)
        if not p.exists():
            print(f"{rel}: not found (run from the repo root)")
            continue
        raw = p.read_text(encoding="utf-8")
        text, n = raw, 0
        for name in NAMES:
            old = f"{name}: ${{{{ vars.{name} }}}}"
            new = f"{name}: ${{{{ vars.{name} || secrets.{name} }}}}"
            if old in text:
                text = text.replace(old, new)
                n += 1
        if not n:
            print(f"{rel}: nothing to change (already patched or the line is not there)")
            continue
        if not dry:
            shutil.copyfile(p, str(p) + ".bak")
            p.write_text(text, encoding="utf-8", newline="")
        print(f"{rel}: {'would patch' if dry else 'patched'} {n} line(s)")


if __name__ == "__main__":
    main()
