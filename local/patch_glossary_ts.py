#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
patch_glossary_ts.py -- adds the per-word grammar fields to `wordRef` in your Koshalaya glossary.ts
(vibhakti, vachana, linga, purusha, lakara, conf, auto).  Safe to run twice; a backup glossary.ts.bak is made.

Usage:  python patch_glossary_ts.py path/to/studio/schemaTypes/glossary.ts
"""
import re
import shutil
import sys
from pathlib import Path

MARK = "// ai-word-fields"
NEW = [
    "defineField({name: 'vibhakti', title: 'Vibhakti in this verse (1-8)', type: 'number', validation: (r) => r.min(1).max(8)}),  " + MARK,
    "defineField({name: 'vachana', title: 'Vachana in this verse', type: 'string', options: {list: ['eka', 'dvi', 'bahu']}}),",
    "defineField({name: 'linga', title: 'Linga in this verse', type: 'string', options: {list: ['masculine', 'feminine', 'neuter', 'any']}}),",
    "defineField({name: 'purusha', title: 'Purusha (verbs)', type: 'string'}),",
    "defineField({name: 'lakara', title: 'Lakara / tense-mood (verbs)', type: 'string'}),",
    "defineField({name: 'conf', title: 'Confidence (machine rows)', type: 'string'}),",
    "defineField({name: 'auto', title: 'Machine-made row (AI draft)', type: 'boolean'}),",
]


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 1
    path = Path(sys.argv[1])
    text = path.read_text(encoding="utf-8")
    if MARK in text:
        print("already patched - nothing to do")
        return 0
    nl = "\r\n" if "\r\n" in text else "\n"
    m = re.search(r"([ \t]*)defineField\(\{name: 'surface'[^\n]*\}\),[ \t]*\r?\n", text)
    if not m:
        print("could not find the `surface` field of wordRef in this file - add the fields by hand:")
        print("\n".join("    " + x for x in NEW))
        return 1
    indent = m.group(1)
    block = "".join(indent + x + nl for x in NEW)
    shutil.copyfile(path, str(path) + ".bak")
    path.write_text(text[:m.end()] + block + text[m.end():], encoding="utf-8", newline="")
    print(f"patched {path} (backup: {path}.bak). Restart the Studio / redeploy the schema.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
