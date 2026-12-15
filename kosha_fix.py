#!/usr/bin/env python3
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
            k.mutate([{"delete": {"query": '*[(_type == "koshaPage" || _type == "koshaPageChunk") && kosha == $k]', "params": {"k": slug}}}])
            sets["cacheTag"] = "s" + str(int(time.time()))
            print("saved pages deleted, every page will be read again by the AI")
        print("unreviewed drafts deleted, progress reset")
    if len(sets) > 1 or unset:
        patch = {"id": j["_id"], "set": sets}
        if unset:
            patch["unset"] = list(dict.fromkeys(unset))
        k.mutate([{"patch": patch}])
    failed = False
    if a.rebuild:
        rc = subprocess.call([sys.executable, str(Path(__file__).resolve().parent / "job" / "kosha_pages.py"), "rebuild", "--job", slug])
        if rc:
            failed = True
            print("\nREBUILD FAILED (read the message just above). The drafts were not changed.")
    if a.export:
        from kosha_pages import load_pages
        pages = load_pages(k, slug)
        Path(f"kosha_pages_{slug}.json").write_text(json.dumps({"kosha": old, "slug": slug, "url": j.get("url"), "pages": pages}, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"{len(pages)} saved pages written to kosha_pages_{slug}.json")
    if failed:
        sys.exit(1)
    print("done")


if __name__ == "__main__":
    main()
