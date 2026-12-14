#!/usr/bin/env python3
"""
patch_kosha_pages.py   (run in the koshalaya-automation repo root AFTER patch_kosha_structure.py; --dry-run to only look)

1. Long meanings are DEFINITIONS, not word meanings: a printed meaning of more than 4 words (set KOSHA_DEFINITION_WORDS to change) is stored as
   an explanation (vyakhya, source "... (Marathi definition)") and no longer in the comma-split "meanings" boxes. Before, a gloss longer than
   120 characters was silently dropped.
2. Every page the AI reads is now also SAVED in Koshalaya (document type koshaPage: the page's transcription incl. the printed text of each entry).
   Pages already read into the GitHub cache are saved too the next time they are met. So the reading is kept for good and can be downloaded.
3. New command  python job/kosha_pages.py rebuild --job SLUG : rebuilds the drafts of a kosha from the saved pages. No PDF, no AI, no quota.
   Use it after you change a RULE of the code (definition length, headword rules, gender table). Pages read by an older version are upgraded
   from their printed text (dash entries = sub-entries of the main headword).
4. kosha_fix.py / Kosha fix workflow get: reread, range, rebuild, export (download all saved pages as a file).
Safe to run twice. Backup: <file>.bak
"""
import shutil, sys
from pathlib import Path

DRY = "--dry-run" in sys.argv
KP = "job/kosha_pages.py"

HELPERS = r'''DEF_WORDS = int(os.environ.get("KOSHA_DEFINITION_WORDS") or 4)      # a printed meaning longer than this many words is a definition
DASHES = "\u2013\u2014-"


def _plain(s):
    return re.sub(r"\s+", "", re.sub(r"[()]", "", kz.nfc(s)))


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
            raw = str(e.get("raw") or "").lstrip()
            sub = bool(raw and raw[0] in DASHES) or bool(hw and hw[0] in DASHES)
            tail = hw.lstrip(DASHES + " ")
            e["sub"], e["printed"] = sub, ("\u2013" if sub else "") + tail
            if sub and main and tail:
                if not _plain(tail).startswith(_plain(main)):
                    e["headword"] = _plain(main) + tail
                e["main_headword"] = main
            else:
                e["headword"] = tail
                main = _headword2({"headword": tail})[0] or main
                e["main_headword"] = main
            changed = True
    return main, changed


def store_pages(kosh, prof, pages):
    """Keep the AI's reading of every page in Koshalaya (koshaPage), so it never has to be paid for twice and can be downloaded."""
    docs = []
    for d in pages:
        if isinstance(d, dict) and d.get("leaf"):
            docs.append({"_id": f"koshaPage-{prof['id']}-{int(d['leaf']):04d}", "_type": "koshaPage", "kosha": prof["id"], "leaf": int(d["leaf"]),
                         "printedPage": str(d.get("printed_page") or "")[:40], "data": json.dumps(d, ensure_ascii=False)})
    if docs:
        try:
            kosh.mutate([{"createOrReplace": x} for x in docs])
        except Exception as e:
            print(f"(pages not saved: {' '.join(str(e).split())[:150]})")


def load_pages(kosh, slug):
    pages, cur = [], 0
    while True:
        rows = kosh.query('*[_type == "koshaPage" && kosha == $k && leaf > $c] | order(leaf asc)[0...100]{leaf, data}', {"k": slug, "c": cur}) or []
        if not rows:
            return pages
        for r in rows:
            try:
                d = json.loads(r["data"])
                d.setdefault("leaf", r["leaf"])
                pages.append(d)
            except ValueError:
                pass
        cur = rows[-1]["leaf"]


def cmd_rebuild(a):
    """Drafts of a kosha rebuilt from its saved pages (no PDF, no AI). Drafts you already approved / rejected / exported stay as they are."""
    if not a.job:
        sys.exit("rebuild needs --job SLUG")
    kosh = kz.koshalaya()
    d = kosh.query('*[_type == "koshaJob" && slug == $s][0]' + JOB_FIELDS, {"s": a.job})
    if not d:
        sys.exit(f"kosha job {a.job} not found in Koshalaya")
    prof = profile_from_job(d)
    pages = load_pages(kosh, prof["id"])
    if not pages:
        sys.exit("no saved pages for this kosha yet (they are saved while it is read)")
    upgrade_entries(pages, "")
    lk = kz.Lookup(kosh)
    lk.probe()
    if not lk.enabled:
        sys.exit("Koshalaya lookup is off (check KOSHALAYA_PROJECT_ID / KOSHALAYA_TOKEN)")
    docs, stats = build_drafts(prof, merge_entries(None, pages), lk)
    if kosh.query('*[_id == $id][0].hidden', {"id": d["_id"]}):
        for x in docs:
            x["hidden"] = True
    kosh.mutate([{"delete": {"query": '*[_type == "glossaryDraft" && kosha == $k && status == "pending"]', "params": {"k": prof["id"]}}}])
    kosh.mutate([{"createIfNotExists": x} for x in docs])
    report(prof, draftsNew=stats["new"], draftsAdd=stats["add"], message=f"Drafts rebuilt from {len(pages)} saved pages ({len(docs)} drafts)")
    print(f"{prof['_name']}: {len(docs)} drafts rebuilt from {len(pages)} saved pages {dict(stats)}")


'''

DEF_OLD = '                words = kz.strlist(gl.get("words"), maxn=10, maxlen=120)'
DEF_NEW = '''                texts = gl.get("words")
                texts = [texts] if isinstance(texts, str) else (texts if isinstance(texts, list) else [])
                texts = [" ".join(str(w).split()) for w in texts if str(w).strip()]
                defs = [x for x in texts if len(x.split()) > DEF_WORDS]
                for x in defs:
                    dvy.append({"text": x[:3000], "author": prof.get("credit", ""), "source": f"{src} ({kz.LANG_NAMES.get(lang, lang or 'translation')} definition)"})
                words = kz.strlist([x for x in texts if x not in defs], maxn=10, maxlen=120)'''

KP_EDITS = [
    ("def cmd_run(prof, a):", HELPERS + "def cmd_run(prof, a):", 1),
    ('            tr = {}\n            for gl in e.get("glosses") or []:', '            tr, dvy = {}, []\n            for gl in e.get("glosses") or []:', 1),
    (DEF_OLD, DEF_NEW, 1),
    ('                vy.append({"text": ex[:3000], "author": prof.get("credit", ""), "source": src})',
     '                vy.append({"text": ex[:3000], "author": prof.get("credit", ""), "source": src})\n            for x in dvy:\n                if x not in vy:\n                    vy.append(x)', 1),
    ("        pages, p = [], n\n", "        main0 = lazy.get(\"main\", \"\")\n        pages, p = [], n\n", 1),
    ("        merged = merge_entries(carry, pages)\n",
     "        _m, _ch = upgrade_entries(pages, main0)\n        if _ch:\n            lazy[\"main\"] = _m\n        merged = merge_entries(carry, pages)\n", 1),
    ("        docs, stats = build_drafts(prof, merged, lk)\n        if docs:", "        docs, stats = build_drafts(prof, merged, lk)\n        store_pages(kosh, prof, pages)\n        if docs:", 1),
    ('    ap.add_argument("cmd", choices=["status", "run", "auto"])', '    ap.add_argument("cmd", choices=["status", "run", "auto", "rebuild"])', 1),
    ('    if a.cmd == "auto":\n        cmd_auto(a)\n        return 0', '    if a.cmd == "rebuild":\n        cmd_rebuild(a)\n        return 0\n    if a.cmd == "auto":\n        cmd_auto(a)\n        return 0', 1),
]

FIX_PY = r'''#!/usr/bin/env python3
"""kosha_fix.py - list the koshas, rename one, change its layout text, reset it, rebuild its drafts, download its saved pages.
Run from GitHub: Actions > "Kosha fix" > Run workflow. Without 'match' it only lists the koshas.
  --match TEXT    pick the kosha whose link, name or short name contains TEXT (must be exactly one)
  --name TEXT     new name (also rewritten inside its drafts that are not exported)
  --layout TEXT   new "How one entry looks" text
  --range A-B|all read only PDF pages A to B (a test), or 'all' = the whole book. Reading then starts again at the first page of the range
  --reset         delete its drafts that are not exported + start reading again (pages already read in the cache are reused: free)
  --reread        like --reset, but ALSO read every page again with the AI (use after you changed the page instructions or the layout text)
  --rebuild       rebuild the drafts from the SAVED pages: no AI, no quota (use after a change of a code rule)
  --export        write all saved pages of the kosha to kosha_pages_<slug>.json (the workflow offers it as a download)
"""
import argparse, json, subprocess, sys, time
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
    ap.add_argument("--range", default="")
    ap.add_argument("--reset", action="store_true")
    ap.add_argument("--reread", action="store_true")
    ap.add_argument("--rebuild", action="store_true")
    ap.add_argument("--export", action="store_true")
    a = ap.parse_args()
    k = kz.koshalaya()
    jobs = k.query('*[_type == "koshaJob"] | order(requestedAt desc){_id, name, slug, url, status, pagesRead, pagesTotal, layout, '
                   '"drafts": count(*[_type == "glossaryDraft" && kosha == ^.slug]), '
                   '"exported": count(*[_type == "glossaryDraft" && kosha == ^.slug && status == "exported"]), '
                   '"saved": count(*[_type == "koshaPage" && kosha == ^.slug])}') or []
    for j in jobs:
        print(f"- {j['name']}\n    slug={j['slug']} status={j.get('status')} pages read {j.get('pagesRead') or 0}/{j.get('pagesTotal') or '?'} "
              f"(saved {j['saved']}) drafts={j['drafts']} (exported {j['exported']})\n    link={j.get('url')}")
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
    sets, unset = {"updatedAt": now}, []
    reset = a.reset or a.reread
    if a.layout:
        sets["layout"] = a.layout[:600]
    if a.name and a.name != old:
        sets["name"] = a.name[:120]
        if not reset:
            docs = k.query('*[_type == "glossaryDraft" && kosha == $k && status != "exported"]{_id, source, entry}', {"k": slug}) or []
            k.mutate([{"patch": {"id": d["_id"], "set": {"source": rewrite(d.get("source") or "", old, a.name), "entry": rewrite(d.get("entry") or {}, old, a.name)}}} for d in docs])
            print(f"name written into {len(docs)} drafts")
    if a.range:
        if a.range.lower() == "all":
            unset += ["pdfFirst", "pdfLast"]
        else:
            x, _, y = a.range.partition("-")
            if not (x.strip().isdigit() and y.strip().isdigit() and 0 < int(x) <= int(y)):
                sys.exit("--range must look like 18-27, or be 'all'")
            sets.update({"pdfFirst": int(x), "pdfLast": int(y)})
        unset += ["nextPage", "carry", "mainHead", "pagesRead", "pagesTotal"]
        sets.update({"status": "queued", "message": "Waiting for the importer to start"})
    if reset:
        if j.get("status") not in ("stopped", "error", "drafts_ready"):
            sys.exit("Press Stop on this kosha in the website first, then cancel its running workflow in GitHub Actions, then run this again.")
        k.mutate([{"delete": {"query": '*[_type == "glossaryDraft" && kosha == $k && status != "exported"]', "params": {"k": slug}}}])
        unset += ["nextPage", "carry", "mainHead", "skippedPages", "pagesRead", "draftsNew", "draftsAdd", "hidden", "hiddenBy", "hiddenAt"]
        sets.update({"status": "queued", "message": "Reset: it will be read again from the first page"})
        if a.reread:
            k.mutate([{"delete": {"query": '*[_type == "koshaPage" && kosha == $k]', "params": {"k": slug}}}])
            sets["cacheTag"] = "s" + str(int(time.time()))
            print("saved pages deleted, every page will be read again by the AI")
        print("unreviewed drafts deleted, progress reset")
    if len(sets) > 1 or unset:
        patch = {"id": j["_id"], "set": sets}
        if unset:
            patch["unset"] = list(dict.fromkeys(unset))
        k.mutate([{"patch": patch}])
    if a.rebuild:
        subprocess.check_call([sys.executable, str(Path(__file__).resolve().parent / "job" / "kosha_pages.py"), "rebuild", "--job", slug])
    if a.export:
        from kosha_pages import load_pages
        pages = load_pages(k, slug)
        Path(f"kosha_pages_{slug}.json").write_text(json.dumps({"kosha": old, "slug": slug, "url": j.get("url"), "pages": pages}, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"{len(pages)} saved pages written to kosha_pages_{slug}.json")
    print("done")


if __name__ == "__main__":
    main()
'''

FIX_YML = '''name: Kosha fix (list / rename / reset / rebuild / download pages)

# Run it by hand: Actions > "Kosha fix" > Run workflow. With "match" empty it only lists the koshas (name, link, status, drafts, saved pages).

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
      range:
        description: "Read only these PDF pages, e.g. 18-27 (a test), or: all. Empty = leave as it is"
        default: ""
      reset:
        description: "Delete its unreviewed drafts and start reading again (pages already in the cache are reused). It must be Stopped first"
        type: boolean
        default: false
      reread:
        description: "Like reset, but every page is read again by the AI (after changing instructions / layout text)"
        type: boolean
        default: false
      rebuild:
        description: "Rebuild its drafts from the saved pages (no AI, no quota)"
        type: boolean
        default: false
      export:
        description: "Make a download (artifact) with all saved pages of this kosha"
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
      - run: pip install -r requirements.txt
      - name: List / rename / reset / rebuild / export
        env:
          MATCH: ${{ inputs.match }}
          NAME: ${{ inputs.name }}
          LAYOUT: ${{ inputs.layout }}
          RANGE: ${{ inputs.range }}
          FLAGS: ${{ inputs.reset && '--reset' || '' }} ${{ inputs.reread && '--reread' || '' }} ${{ inputs.rebuild && '--rebuild' || '' }} ${{ inputs.export && '--export' || '' }}
        run: python kosha_fix.py --match "$MATCH" --name "$NAME" --layout "$LAYOUT" --range "$RANGE" $FLAGS
      - uses: actions/upload-artifact@v4
        if: always()
        with:
          name: kosha-pages
          path: kosha_pages_*.json
          if-no-files-found: ignore
'''


def patch(rel, edits, marker):
    p = Path(rel)
    if not p.exists():
        print(f"{rel}: not found (run in the koshalaya-automation repo root)")
        return
    raw = p.read_text(encoding="utf-8")
    nl = "\r\n" if "\r\n" in raw else "\n"
    t = raw.replace("\r\n", "\n")
    if marker in t:
        print(f"{rel}: already patched")
        return
    if "def gram_info(" not in t:
        print(f"{rel}: SKIPPED, run patch_kosha_structure.py first")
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


def write(rel, text, marker):
    p = Path(rel)
    if p.exists() and marker in p.read_text(encoding="utf-8"):
        print(f"{rel}: already up to date")
        return
    if not DRY:
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists():
            shutil.copyfile(p, str(p) + ".bak")
        p.write_text(text, encoding="utf-8", newline="\n")
    print(f"{rel}: {'would write' if DRY else 'written'}")


if __name__ == "__main__":
    patch(KP, KP_EDITS, "def cmd_rebuild(")
    if Path(KP).exists():
        write("kosha_fix.py", FIX_PY, "--reread")
        write(".github/workflows/kosha-fix.yml", FIX_YML, "reread:")
