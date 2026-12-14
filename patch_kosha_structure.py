#!/usr/bin/env python3
"""
patch_kosha_structure.py   (run in the root of the koshalaya-automation repo, and again in samhitalay-automation; --dry-run to only look)

Fixes how a kosha page is read (found by comparing the drafts with the printed pages of the Joshi "Ayurvediya Shabdakosha"):
  1. Gender / part of speech: printed as  पु.  स्त्री.  न.  वि.  अव्य.  क्रि. ... right after the headword. The website form has no place for these
     abbreviations, so they were never mapped and every draft showed "noun / (no gender)". They are built in now (and combinations like पु.न.).
  2. Headword: a line that starts with a dash  –दाह  means "main headword + दाह" (a compound under the main word). The importer made the
     lemma "दाह". Now the AI also reports which MAIN headword it hangs under (remembered from page to page) and writes the complete word.
  3. Parentheses: "(अन्यतो) वात" -> lemma अन्यतोवात, the form without the brackets (वात) is kept as an alternative spelling.
  4. Meaning without a language label (Sanskrit-Sanskrit-Marathi books print the Marathi with no "मरा."): it is now read as a meaning in the
     language named in "How one entry looks", instead of being left in the raw text.
  5. The subject label (शारीर०, रोगलक्षण०, वनस्पति०) is kept, and the review card shows the headword AS PRINTED, so you can check it.
  6. Two columns per page are read left column first; the footer "आ. को. ३" is ignored.
  7. A "cacheTag" on a kosha makes the importer ignore pages cached by an older run (needed after a reset, otherwise the old reading is reused).
Also creates  kosha_fix.py  and  .github/workflows/kosha-fix.yml  (rename a kosha / reset it) in the koshalaya repo.
Safe to run twice. Backup: <file>.bak
"""
import shutil, sys
from pathlib import Path

DRY = "--dry-run" in sys.argv

KP = "job/kosha_pages.py"

HELPERS = r'''GRAM_TOKENS = {"पु": "m", "पुं": "m", "स्त्री": "f", "न": "n", "नपुं": "n", "वि": "adj", "त्रि": "adj", "अव्य": "ind",
               "क्रि": "verb", "धा": "dhatu", "सर्व": "pron"}
GRAM_RE = re.compile("|".join(sorted(GRAM_TOKENS, key=len, reverse=True)))
LINGA_OF = {"m": "masculine", "f": "feminine", "n": "neuter"}
POS_OF = {"adj": "adjective", "ind": "indeclinable", "verb": "verb", "dhatu": "dhatu", "pron": "pronoun"}


def gram_info(label, gram_map):
    """Printed grammar abbreviation (पु. / स्त्री. / न. / वि. / पु.न. ...) -> {pos, linga}. The book's own table (gram_map, normalised keys) wins."""
    k = _norm_label(re.sub(r"[,;/]", "", str(label or "")))
    if not k:
        return None
    if k in gram_map:
        return gram_map[k]
    toks = GRAM_RE.findall(k)
    if not toks or "".join(toks) != k:
        return None
    kinds = [GRAM_TOKENS[t] for t in toks]
    for x in kinds:
        if x in POS_OF:
            return {"pos": POS_OF[x], "linga": "any"} if x == "adj" else {"pos": POS_OF[x]}
    sexes = list(dict.fromkeys(x for x in kinds if x in LINGA_OF))
    if not sexes:
        return None
    return {"pos": "noun", "linga": LINGA_OF[sexes[0]] if len(sexes) == 1 else "any"}


def guess_default_lang(layout):
    """\"... then the meaning in Marathi\" in the layout text -> mr (only when exactly one language is named)."""
    t = str(layout or "").lower()
    found = [c for c, n in kz.LANG_NAMES.items() if n.lower() in t]
    return found[0] if len(found) == 1 else ""


def _headword2(e):
    """The AI's complete headword (dash + main word joined) -> (headword, alternative spellings). Brackets: (अन्यतो) वात -> अन्यतोवात, alt वात."""
    t = kz.nfc(e.get("headword"))
    alts = [kz.nfc(v) for v in (e.get("variants") or []) if isinstance(v, str)]
    if "(" in t or ")" in t:
        without = re.sub(r"\s+", "", re.sub(r"\([^)]*\)", "", t))
        t = re.sub(r"\s+", "", re.sub(r"[()]", "", t))
        alts.append(without)
    hw, more = _headword(t)
    return hw, [a for a in dict.fromkeys(more + alts) if a and a != hw and not a.startswith(("-", "\u2013", "\u2014"))]


def _track_main(lazy, data):
    """Remember the main headword in force at the end of a page (the next page's first dash entries hang under it)."""
    for e in (data.get("entries") or []):
        if isinstance(e, dict) and isinstance(e.get("main_headword"), str) and e["main_headword"].strip():
            lazy["main"] = kz.nfc(e["main_headword"])


'''

NEW_FIELDS = (
    r'''        "  \"printed\": the headword EXACTLY as printed, with any leading dash and any parentheses (a leading dash means: the main headword above is repeated here),\n"''' + "\n"
    r'''        "  \"sub\": true if the printed headword starts with a dash (a compound / sub-entry of the main headword), else false,\n"''' + "\n"
    r'''        "  \"main_headword\": the MAIN headword this entry hangs under (a normal entry: its own headword; a dash entry: the main headword above it; "''' + "\n"
    r'''        "main_headword_at_top_of_page in ABOUT THE BOOK is the one in force when this page starts), brackets removed,\n"''' + "\n"
    r'''        "  \"headword\": the COMPLETE word in Devanagari, no trailing danda or numbering. For a dash entry join main headword + printed part into ONE word "''' + "\n"
    r'''        "(main अङ्गुलि + printed –दाह gives अङ्गुलिदाह). Letters printed in parentheses belong to the word: write them without the brackets,\n"''' + "\n"
    r'''        "  \"variants\": [other forms, e.g. the word without the parenthesised part],\n"''' + "\n"
    r'''        "  \"subject\": the subject label printed after the grammar abbreviation (like शारीर०, रोगलक्षण०, वनस्पति०, स्थानविशेषः), or \"\",\n"'''
)
OLD_HEADWORD = r'''        "  \"headword\": the bold word that starts the entry, in Devanagari, without the trailing danda or numbering,\n"'''

OLD_RULES = r'''        "Rules: entries in reading order (if the image shows two pages side by side, read the LEFT page first, columns top to bottom); ignore running headers, "'''
NEW_RULES = (
    r'''        "Rules: entries in reading order (if the image shows two pages side by side, read the LEFT page first; inside a page read the whole LEFT column "''' + "\n"
    r'''        "top to bottom, then the whole RIGHT column); ignore running headers, "''' + "\n"
    r'''        "the footer line (book abbreviation + page number, like 'आ. को. ३'), "''' + "\n"
    r'''        "and treat text printed after the Sanskrit explanation WITHOUT a language label as a meaning in the book's translation language (see layout): put it in glosses with label \"\" "''' + "\n"
    r'''        "and that language code, a short definition may be ONE item of words; "'''
)

OLD_CTX = r'''"gram_abbreviations": list(prof["gram_abbreviations"].keys()), "reference_abbreviations": prof["reference_abbreviations"]}'''
NEW_CTX = r'''"gram_abbreviations": list(prof["gram_abbreviations"].keys()), "reference_abbreviations": prof["reference_abbreviations"],
           "main_headword_at_top_of_page": main_head}'''

KP_EDITS = [
    ("def merge_entries(carry, pages):", HELPERS + "def merge_entries(carry, pages):", 1),
    ("def page_prompt(prof):", 'def page_prompt(prof, main_head=""):', 1),
    (OLD_CTX, NEW_CTX, 1),
    (OLD_HEADWORD, NEW_FIELDS, 1),
    (OLD_RULES, NEW_RULES, 1),
    ('        return lazy["pool"].ask(SYSTEM, prompt, image=raw, mime="image/jpeg", validate=_check)',
     '        return lazy["pool"].ask(SYSTEM, page_prompt(prof, lazy.get("main", "")), image=raw, mime="image/jpeg", validate=_check)', 1),
    ("'*[_id == $id][0]{nextPage, carry, skippedPages, draftsNew, draftsAdd}'", "'*[_id == $id][0]{nextPage, carry, skippedPages, draftsNew, draftsAdd, mainHead}'", 1),
    ('out, prompt, lazy = _out(prof), page_prompt(prof), {}', 'out, prompt, lazy = _out(prof), page_prompt(prof), {"main": st.get("mainHead") or ""}', 1),
    ("            pages.append(data)\n            done_to, p = p, p + 1", "            _track_main(lazy, data)\n            pages.append(data)\n            done_to, p = p, p + 1", 1),
    ('        if carry:\n            fields["carry"] = json.dumps(carry, ensure_ascii=False)',
     '        fields["mainHead"] = lazy.get("main", "")\n        if carry:\n            fields["carry"] = json.dumps(carry, ensure_ascii=False)', 1),
    ('            g = gram_map.get(_norm_label(e.get("gram")))', '            g = gram_info(e.get("gram"), gram_map)', 1),
    ('        hw, alts = _headword(e.get("headword"))', '        hw, alts = _headword2(e)', 1),
    ('    src_name = prof["short_name"]', '    src_name = prof["short_name"]\n    default_lang = guess_default_lang(prof.get("layout"))', 1),
    ('lang = str(gl.get("lang") or "").strip().lower() or lang_map.get(_norm_label(gl.get("label")), "")',
     'lang = str(gl.get("lang") or "").strip().lower() or lang_map.get(_norm_label(gl.get("label")), "") or default_lang', 1),
    ('"rawText": raws, "createdAt": now}',
     '"rawText": raws, "createdAt": now, "printed": kz.nfc(items[0].get("printed"))[:80], "subject": kz.nfc(items[0].get("subject"))[:60],\n'
     '               "subOf": kz.nfc(items[0].get("main_headword"))[:60] if items[0].get("sub") else ""}', 1),
    ('    d = STATE / prof["id"] / "out"', '    d = STATE / prof["id"] / ("out-" + prof["cache_tag"] if prof.get("cache_tag") else "out")', 1),
    ('"layout": d.get("layout") or "", "pdf_first": d.get("pdfFirst"),', '"layout": d.get("layout") or "", "cache_tag": d.get("cacheTag") or "", "pdf_first": d.get("pdfFirst"),', 1),
    ("JOB_FIELDS = ('{_id, name, slug, url, workCode, credit, layout, pdfFirst, pdfLast, status, '", "JOB_FIELDS = ('{_id, name, slug, url, workCode, credit, layout, cacheTag, pdfFirst, pdfLast, status, '", 1),
]

GAPI = "review-app/functions/api/gloss/[[path]].js"
GAPI_EDITS = [("entry, timesUsed, contexts, source, rawText, reviewedBy, reviewedAt, editedBy}", "entry, timesUsed, contexts, source, rawText, reviewedBy, reviewedAt, editedBy, printed, subject, subOf}", 1)]

GUI = "review-app/src/GlossaryReview.jsx"
GUI_EDITS = [(
    "      {(d.contexts || []).map((c, i) => <div key={i}><small>{c.cite}: {c.text}</small></div>)}",
    "      {(d.printed || d.subject || d.subOf) && <div><small className=\"muted\">printed: <b>{d.printed || ''}</b>{d.subOf ? ` · under ${d.subOf}` : ''}{d.subject ? ` · ${d.subject}` : ''}</small></div>}\n"
    "      {(d.contexts || []).map((c, i) => <div key={i}><small>{c.cite}: {c.text}</small></div>)}", 1)]

FIX_PY = r'''#!/usr/bin/env python3
"""kosha_fix.py - list the koshas, rename one, set its layout text, or reset it (delete its unreviewed drafts and read it again from page 1).
Run from GitHub: Actions > "Kosha fix" > Run workflow. Without 'match' it only lists the koshas.
  --match TEXT   pick the kosha whose link, name or short name contains TEXT (must be exactly one)
  --name  TEXT   new name (also rewritten inside its drafts, unless --reset)
  --layout TEXT  new "How one entry looks" text
  --reset        delete its drafts that are not exported yet + restart reading from the first page (needs the kosha to be Stopped)
"""
import argparse, json, os, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "job"))
import koshalaya as kz


def rewrite(o, old, new):
    if isinstance(o, str):
        return o.replace(old, new)
    if isinstance(o, list):
        return [rewrite(x, old, new) for x in o]
    if isinstance(o, dict):
        return {k: rewrite(v, old, new) for k, v in o.items()}
    return o


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--match", default="")
    ap.add_argument("--name", default="")
    ap.add_argument("--layout", default="")
    ap.add_argument("--reset", action="store_true")
    a = ap.parse_args()
    k = kz.koshalaya()
    jobs = k.query('*[_type == "koshaJob"] | order(requestedAt desc){_id, name, slug, url, status, pagesRead, pagesTotal, layout, '
                   '"drafts": count(*[_type == "glossaryDraft" && kosha == ^.slug]), '
                   '"exported": count(*[_type == "glossaryDraft" && kosha == ^.slug && status == "exported"])}') or []
    for j in jobs:
        print(f"- {j['name']}\n    slug={j['slug']} status={j.get('status')} pages {j.get('pagesRead') or 0}/{j.get('pagesTotal') or '?'} "
              f"drafts={j['drafts']} (exported {j['exported']})\n    link={j.get('url')}")
    if not a.match:
        return
    m = a.match.lower()
    hit = [j for j in jobs if m in f"{j.get('url','')} {j['name']} {j['slug']}".lower()]
    if len(hit) != 1:
        sys.exit(f"'match' must pick exactly one kosha, it picked {len(hit)}. Use a more specific text.")
    j = hit[0]
    slug, old = j["slug"], j["name"]
    print(f"\npicked: {old}  ({j.get('url')})")
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    sets = {"updatedAt": now}
    if a.layout:
        sets["layout"] = a.layout[:600]
    if a.name and a.name != old:
        sets["name"] = a.name[:120]
        if not a.reset:
            docs = k.query('*[_type == "glossaryDraft" && kosha == $k && status != "exported"]{_id, source, entry}', {"k": slug}) or []
            muts = [{"patch": {"id": d["_id"], "set": {"source": rewrite(d.get("source") or "", old, a.name), "entry": rewrite(d.get("entry") or {}, old, a.name)}}}
                    for d in docs]
            k.mutate(muts)
            print(f"name written into {len(docs)} drafts")
    unset = []
    if a.reset:
        if j.get("status") not in ("stopped", "error", "drafts_ready"):
            sys.exit("Press Stop on this kosha in the website first, then cancel its running workflow in GitHub Actions, then run this again.")
        k.mutate([{"delete": {"query": '*[_type == "glossaryDraft" && kosha == $k && status != "exported"]', "params": {"k": slug}}}])
        unset = ["nextPage", "carry", "mainHead", "skippedPages", "pagesRead", "draftsNew", "draftsAdd", "hidden", "hiddenBy", "hiddenAt"]
        sets.update({"status": "queued", "message": "Reset: it will be read again from the first page", "cacheTag": "s" + str(int(time.time()))})
        print("unreviewed drafts deleted, progress reset (the old reading is not reused)")
    patch = {"id": j["_id"], "set": sets}
    if unset:
        patch["unset"] = unset
    k.mutate([{"patch": patch}])
    print("done")


if __name__ == "__main__":
    main()
'''

FIX_YML = '''name: Kosha fix (list / rename / reset a kosha)

# Run it by hand: Actions > "Kosha fix" > Run workflow. With "match" empty it only lists the koshas (name, link, status, drafts).

on:
  workflow_dispatch:
    inputs:
      match:
        description: "Part of the kosha's link or name that picks it, e.g. ayurvediya. Empty = only list"
        default: ""
      name:
        description: "New name (optional)"
        default: ""
      layout:
        description: "New 'How one entry looks' text (optional)"
        default: ""
      reset:
        description: "Delete its unreviewed drafts and read it again from page 1 (it must be Stopped first)"
        type: boolean
        default: false

concurrency:
  group: koshalaya-ai
  cancel-in-progress: false

jobs:
  fix:
    runs-on: ubuntu-latest
    env:
      KOSHALAYA_TOKEN: ${{ secrets.KOSHALAYA_TOKEN }}
      KOSHALAYA_PROJECT_ID: ${{ vars.KOSHALAYA_PROJECT_ID }}
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: pip install requests
      - name: List / rename / reset
        env:
          MATCH: ${{ inputs.match }}
          NAME: ${{ inputs.name }}
          LAYOUT: ${{ inputs.layout }}
          RESET: ${{ inputs.reset && '--reset' || '' }}
        run: python kosha_fix.py --match "$MATCH" --name "$NAME" --layout "$LAYOUT" $RESET
'''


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


def create(rel, text):
    p = Path(rel)
    if p.exists():
        print(f"{rel}: exists, left as it is")
        return
    if not DRY:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")
    print(f"{rel}: {'would create' if DRY else 'created'}")


if __name__ == "__main__":
    if not any(Path(x).exists() for x in (KP, GAPI, GUI)):
        sys.exit("Run this in the root of the koshalaya-automation or samhitalay-automation repo.")
    patch(KP, KP_EDITS, "def gram_info(")
    patch(GAPI, GAPI_EDITS, "printed, subject, subOf}")
    patch(GUI, GUI_EDITS, "d.subOf")
    if Path(KP).exists():
        create("kosha_fix.py", FIX_PY)
        create(".github/workflows/kosha-fix.yml", FIX_YML)
