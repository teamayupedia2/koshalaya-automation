#!/usr/bin/env python3
"""
patch_kosha_languages.py   (run in BOTH repos, after the other patches; --dry-run to only look)

No fixed list of languages any more.
koshalaya-automation (job/kosha_pages.py):
  * The AI is told to give the ISO 639 code of ANY language it finds (si for Sinhala, pi Pali, ur Urdu ...), worked out from the label and the script.
    Codes like "sin", "Sinhala", "si-LK" are cleaned to the 2-3 letter code.
  * A meaning whose language still cannot be told is no longer thrown away: it is written into the draft's note
    ("Meanings whose language was not recognised: सिं.: अंगूरु"), so you see it and can add it by hand.
samhitalay-automation (review-app, Glossary tab):
  * New language names are shown (Sinhala, Pali, Urdu ...) and a "+ language" box under the meanings lets you add any language code by hand.
Safe to run twice. Backup: <file>.bak
"""
import shutil, sys
from pathlib import Path

DRY = "--dry-run" in sys.argv

HELPERS = r'''LANG_CODE = re.compile(r"^[a-z]{2,3}$")
LANG_BY_NAME = {n.lower(): c for c, n in kz.LANG_NAMES.items()}
LANG_BY_NAME.update({"sinhala": "si", "sinhalese": "si", "sanskrit": "sa", "latin": "la", "pali": "pi", "prakrit": "pra", "urdu": "ur", "assamese": "as",
                     "sindhi": "sd", "tibetan": "bo", "persian": "fa", "arabic": "ar", "kashmiri": "ks", "konkani": "kok", "burmese": "my", "thai": "th",
                     "german": "de", "french": "fr", "sin": "si", "tam": "ta", "mal": "ml", "ben": "bn", "hin": "hi", "mar": "mr", "guj": "gu", "tel": "te",
                     "kan": "kn", "eng": "en", "san": "sa", "lat": "la"})


def lang_code(s):
    """Any language: 'Sinhala' / 'sin' / 'si-LK' -> 'si'. Empty when it is not a code."""
    t = str(s or "").strip().lower().replace("_", "-")
    t = LANG_BY_NAME.get(t, t).split("-")[0]
    t = LANG_BY_NAME.get(t, t)
    return t if LANG_CODE.match(t) else ""


'''

KP = "job/kosha_pages.py"
KP_EDITS = [
    ("def cmd_run(prof, a):", HELPERS + "def cmd_run(prof, a):", 1),
    (r'''best guess among mr, gu, hi, en, bn, ta, te, kn, ml, la or \"\" if unsure, ''',
     r'''the ISO 639 code of the language, lowercase, 2 or 3 letters, for ANY language (e.g. mr, gu, hi, en, bn, ta, te, kn, ml, si for Sinhala, pi for Pali, la for Latin names): work it out from the label and the script, \"\" only if truly unsure, ''', 1),
    ('lang = str(gl.get("lang") or "").strip().lower() or lang_map.get(_norm_label(gl.get("label")), "") or default_lang',
     'lang = lang_code(gl.get("lang")) or lang_code(lang_map.get(_norm_label(gl.get("label")), "")) or default_lang', 1),
    ('                if not words or (lang not in kz.LANG_NAMES and lang not in ("la", "sa")):\n                    continue',
     '                if not words:\n                    continue\n                if not lang:\n                    unplaced.append(f"{gl.get(\'label\') or \'?\'}: {\', \'.join(words)}")\n                    continue', 1),
    ("        senses, vy, syns, refs, trs, raws, alts = [], [], [], [], {}, [], []",
     "        senses, vy, syns, refs, trs, raws, alts = [], [], [], [], {}, [], []\n        unplaced = []", 1),
    ('        entry = {k: v for k, v in entry.items() if v not in ("", [], {})}',
     '        if unplaced:\n            entry["note"] = (str(entry.get("note") or "") + " Meanings whose language was not recognised: " + "; ".join(unplaced)).strip()\n'
     '        entry = {k: v for k, v in entry.items() if v not in ("", [], {})}', 1),
]

UI = "review-app/src/GlossaryReview.jsx"
UI_EDITS = [
    ("la: 'Latin', sa: 'Sanskrit'}",
     "la: 'Latin', sa: 'Sanskrit', si: 'Sinhala', pi: 'Pali', pa: 'Punjabi', or: 'Odia', ne: 'Nepali', ur: 'Urdu', as: 'Assamese', sd: 'Sindhi', bo: 'Tibetan', fa: 'Persian', ar: 'Arabic', de: 'German', fr: 'French'}", 1),
    ("  const [busy, setBusy] = useState(false)\n", "  const [busy, setBusy] = useState(false)\n  const [nl, setNl] = useState('')\n", 1),
    ("        {editable && langs.map((k) => (", "        {editable && Object.keys(tr).map((k) => (", 1),
    ("""placeholder="meanings, comma separated" /></div>
        ))}""",
     """placeholder="meanings, comma separated" /></div>
        ))}
        {editable && (
          <div><input style={{width: 150}} value={nl} onChange={(x) => setNl(x.target.value)} placeholder="+ language code, e.g. si" />{' '}
            <button type="button" className="alt" onClick={() => { const c = nl.trim().toLowerCase(); if (/^[a-z]{2,3}$/.test(c) && !(c in tr)) setTr({...tr, [c]: ''}); setNl('') }}>add language</button></div>
        )}""", 1),
]


def patch(rel, edits, marker):
    p = Path(rel)
    if not p.exists():
        return
    raw = p.read_text(encoding="utf-8")
    nl = "\r\n" if "\r\n" in raw else "\n"
    t = raw.replace("\r\n", "\n")
    if marker in t:
        print(f"{rel}: already patched")
        return
    for old, new, n in edits:
        if t.count(old) != n:
            print(f"{rel}: SKIPPED, expected text found {t.count(old)}x instead of {n}x: {old[:70]!r}")
            return
    for old, new, n in edits:
        t = t.replace(old, new)
    if not DRY:
        shutil.copyfile(p, str(p) + ".bak")
        p.write_text(t.replace("\n", nl), encoding="utf-8", newline="")
    print(f"{rel}: {'would patch' if DRY else 'patched'}")


if __name__ == "__main__":
    if not any(Path(x).exists() for x in (KP, UI)):
        sys.exit("Run this in the root of the koshalaya-automation or samhitalay-automation repo.")
    patch(KP, KP_EDITS, "def lang_code(")
    patch(UI, UI_EDITS, "add language")
