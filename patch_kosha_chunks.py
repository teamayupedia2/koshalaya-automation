#!/usr/bin/env python3
"""
patch_kosha_chunks.py   (run in the koshalaya-automation repo root; --dry-run to only look)
USE THIS INSTEAD OF patch_kosha_rebuild.py. Safe to run twice. Backups: <file>.bak

PROBLEM 1  "Kosha fix" -> rebuild failed: the kosha had 0 saved pages (230 were read by an older run that kept
           them only in the GitHub cache), so rebuild exited with "no saved pages".
PROBLEM 2  Sanity is 80% full: one koshaPage document per page would add ~2,400 documents.

WHAT THIS DOES
  * Pages are stored PACKED: 25 pages in ONE document (type koshaPageChunk). 1,779 pages = 72 documents (not 1,779).
  * rebuild first
      1. packs the old one-page-per-document koshaPage docs (if any) into chunks and DELETES them  -> frees documents,
      2. copies every page found in the GitHub cache (.kosha_state/<slug>/out*/pNNNN.json) into chunks,
      3. rebuilds the drafts from the saved pages (no AI, no quota). Approved/rejected/exported drafts are not touched.
  * kosha-fix.yml restores the same GitHub cache as the import workflow, so the cached pages can be found.
  * kosha_fix.py: a failing rebuild gives a clear message (no traceback); --export still runs; --reread also deletes the chunks.
"""
import shutil, sys
from pathlib import Path

DRY = "--dry-run" in sys.argv
changed = False


def patch(path, edits):
    global changed
    p = Path(path)
    if not p.exists():
        sys.exit(f"{path} not found - run this from the repo root")
    s = orig = p.read_text(encoding="utf-8")
    for tag, old, new in edits:
        if new in s:
            print(f"  [{path}] {tag}: already done")
            continue
        if old not in s:
            sys.exit(f"  [{path}] {tag}: expected text not found - file changed by hand (or patch_kosha_rebuild.py was applied: restore the .bak files first)")
        s = s.replace(old, new, 1)
        print(f"  [{path}] {tag}: patched")
    if s != orig:
        changed = True
        if not DRY:
            shutil.copy(p, str(p) + ".bak")
            p.write_text(s, encoding="utf-8")


# ------------------------------------------------------------------ job/kosha_pages.py
OLD_STORE_LOAD_START = "def store_pages(kosh, prof, pages):"
OLD_STORE = '''def store_pages(kosh, prof, pages):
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
'''
NEW_STORE = '''CHUNK = 25          # pages per koshaPageChunk document: 1,779 pages = 72 documents instead of 1,779


def store_pages(kosh, prof, pages):
    """Keep the AI's reading of every page in Koshalaya, PACKED: CHUNK pages in one document (type koshaPageChunk)."""
    by = {}
    for d in pages:
        if isinstance(d, dict) and d.get("leaf"):
            by.setdefault((int(d["leaf"]) - 1) // CHUNK, {})[int(d["leaf"])] = d
    for c, new in sorted(by.items()):
        _id = f"koshaPageChunk-{prof['id']}-{c:04d}"
        try:
            row = kosh.query('*[_id == $id][0].data', {"id": _id})
            cur = {int(p["leaf"]): p for p in json.loads(row)} if row else {}
            cur.update(new)
            leaves = sorted(cur)
            kosh.mutate([{"createOrReplace": {"_id": _id, "_type": "koshaPageChunk", "kosha": prof["id"], "first": leaves[0], "last": leaves[-1],
                                              "count": len(leaves), "data": json.dumps([cur[k] for k in leaves], ensure_ascii=False)}}])
        except Exception as e:
            print(f"(pages {min(new)}-{max(new)} not saved: {' '.join(str(e).split())[:150]})")


def load_pages(kosh, slug):
    """All saved pages of a kosha, in page order (packed chunks, plus old one-page koshaPage documents if any are left)."""
    got, cur = {}, 0
    while True:
        rows = kosh.query('*[_type == "koshaPage" && kosha == $k && leaf > $c] | order(leaf asc)[0...100]{leaf, data}', {"k": slug, "c": cur}) or []
        if not rows:
            break
        for r in rows:
            try:
                d = json.loads(r["data"])
                d.setdefault("leaf", r["leaf"])
                got[int(d["leaf"])] = d
            except ValueError:
                pass
        cur = rows[-1]["leaf"]
    cur = 0
    while True:
        rows = kosh.query('*[_type == "koshaPageChunk" && kosha == $k && first > $c] | order(first asc)[0...10]{first, data}', {"k": slug, "c": cur}) or []
        if not rows:
            break
        for r in rows:
            try:
                for d in json.loads(r["data"]):
                    got[int(d["leaf"])] = d
            except (ValueError, KeyError, TypeError):
                pass
        cur = rows[-1]["first"]
    return [got[k] for k in sorted(got)]


def pack_old_pages(kosh, prof):
    """Old one-page-per-document koshaPage docs -> packed chunks, then delete the old ones (frees documents). Returns how many were packed."""
    n = kosh.query('count(*[_type == "koshaPage" && kosha == $k])', {"k": prof["id"]}) or 0
    if not n:
        return 0
    pages, cur = [], 0
    while True:
        rows = kosh.query('*[_type == "koshaPage" && kosha == $k && leaf > $c] | order(leaf asc)[0...100]{leaf, data}', {"k": prof["id"], "c": cur}) or []
        if not rows:
            break
        for r in rows:
            try:
                d = json.loads(r["data"])
                d.setdefault("leaf", r["leaf"])
                pages.append(d)
            except ValueError:
                pass
        cur = rows[-1]["leaf"]
    store_pages(kosh, prof, pages)
    if len(load_pages_chunks_only(kosh, prof["id"])) >= len(pages):        # only delete the old documents when the packed copy is complete
        kosh.mutate([{"delete": {"query": '*[_type == "koshaPage" && kosha == $k]', "params": {"k": prof["id"]}}}])
        print(f"{len(pages)} one-page documents packed into chunks and deleted ({n} documents freed, {-(-len(pages) // CHUNK)} used)")
    else:
        print("(packing the old page documents was incomplete: the old ones are kept)")
    return len(pages)


def load_pages_chunks_only(kosh, slug):
    got, cur = {}, 0
    while True:
        rows = kosh.query('*[_type == "koshaPageChunk" && kosha == $k && first > $c] | order(first asc)[0...10]{first, data}', {"k": slug, "c": cur}) or []
        if not rows:
            return got
        for r in rows:
            try:
                for d in json.loads(r["data"]):
                    got[int(d["leaf"])] = d
            except (ValueError, KeyError, TypeError):
                pass
        cur = rows[-1]["first"]


def import_cached_pages(kosh, prof):
    """Pages read by an older run exist only as files in the GitHub cache (.kosha_state/<slug>/out*/pNNNN.json): pack them into Koshalaya."""
    out, pages = _out(prof), []
    for f in sorted(out.glob("p[0-9][0-9][0-9][0-9].json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if isinstance(d, dict) and isinstance(d.get("entries"), list):
            d.setdefault("leaf", int(f.stem[1:]))
            pages.append(d)
    if pages:
        store_pages(kosh, prof, pages)
    print(f"{len(pages)} pages found in the cache folder {out}" + (f" and saved in {-(-len(pages) // CHUNK)} packed documents" if pages else ""))
    return len(pages)
'''

OLD_RB = '''    pages = load_pages(kosh, prof["id"])
    if not pages:
        sys.exit("no saved pages for this kosha yet (they are saved while it is read)")
    upgrade_entries(pages, "")'''
NEW_RB = '''    pack_old_pages(kosh, prof)                      # frees the old one-page documents
    import_cached_pages(kosh, prof)                 # pages an older run kept only in the GitHub cache
    pages = load_pages(kosh, prof["id"])
    if not pages:
        sys.exit("no saved pages and no cached pages for this kosha. The pages it read earlier are gone (the GitHub cache expired). "
                 "Run 'Kosha fix' with reread for this kosha, then 'Kosha import': the AI reads the pages again and they are saved (packed) this time.")
    print(f"{len(pages)} saved pages (pages {pages[0].get('leaf')}-{pages[-1].get('leaf')})")
    upgrade_entries(pages, "")'''

patch("job/kosha_pages.py", [("packed page storage", OLD_STORE, NEW_STORE), ("rebuild uses cache + packing", OLD_RB, NEW_RB)])

# ------------------------------------------------------------------ kosha_fix.py
OLD_RR = '''k.mutate([{"delete": {"query": '*[_type == "koshaPage" && kosha == $k]', "params": {"k": slug}}}])'''
NEW_RR = '''k.mutate([{"delete": {"query": '*[(_type == "koshaPage" || _type == "koshaPageChunk") && kosha == $k]', "params": {"k": slug}}}])'''
OLD_CALL = '''    if a.rebuild:
        subprocess.check_call([sys.executable, str(Path(__file__).resolve().parent / "job" / "kosha_pages.py"), "rebuild", "--job", slug])
'''
NEW_CALL = '''    failed = False
    if a.rebuild:
        rc = subprocess.call([sys.executable, str(Path(__file__).resolve().parent / "job" / "kosha_pages.py"), "rebuild", "--job", slug])
        if rc:
            failed = True
            print("\\nREBUILD FAILED (read the message just above). The drafts were not changed.")
'''
OLD_END = '''    print("done")


if __name__'''
NEW_END = '''    if failed:
        sys.exit(1)
    print("done")


if __name__'''
patch("kosha_fix.py", [("reread deletes chunks too", OLD_RR, NEW_RR), ("rebuild without traceback", OLD_CALL, NEW_CALL), ("exit code", OLD_END, NEW_END)])

# ------------------------------------------------------------------ workflow
OLD_ENV = '''      KOSHALAYA_PROJECT_ID: ${{ vars.KOSHALAYA_PROJECT_ID }}
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: pip install -r requirements.txt
'''
NEW_ENV = '''      KOSHALAYA_PROJECT_ID: ${{ vars.KOSHALAYA_PROJECT_ID }}
      KOSHA_STATE: ${{ github.workspace }}/.kosha_state
      KOSHA_TMP: ${{ github.workspace }}/.kosha_tmp
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: pip install -r requirements.txt
      - run: mkdir -p .kosha_state
      - uses: actions/cache/restore@v4          # pages an older import run read are only in this cache
        with:
          path: .kosha_state
          key: kosha-fix-${{ github.run_id }}
          restore-keys: kosha-
'''
patch(".github/workflows/kosha-fix.yml", [("restore the import cache", OLD_ENV, NEW_ENV)])

print("\n(dry run - nothing written)" if DRY else ("\nDone. Commit: kosha_fix.py, job/kosha_pages.py, .github/workflows/kosha-fix.yml" if changed else "\nNothing to do."))
