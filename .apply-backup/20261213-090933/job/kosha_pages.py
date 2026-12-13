#!/usr/bin/env python3
"""Kosha import: a SCANNED dictionary (kosha) PDF -> the AI reads every page -> review drafts in Koshalaya.

  python job/kosha_pages.py status --profile ashtanga_hridaya_kosha
  python job/kosha_pages.py read   --profile ashtanga_hridaya_kosha [--first 79 --last 84] [--max-pages 5]
  python job/kosha_pages.py drafts --profile ashtanga_hridaya_kosha
  python job/kosha_pages.py auto   [--profile NAME]    read what is left, then (when every page is read) write the drafts.
                                                       Without --profile: every name listed in kosha/enabled.txt.

Profiles: kosha/<name>.json (what the book looks like, abbreviations, PDF link, page range pdf_first / pdf_last).
A headword Koshalaya already has only GAINS items (kind "add"); nothing is overwritten. Drafts are reviewed on the review website.
"""
import argparse
import collections
import json
import os
import re
import sys
import time
from pathlib import Path

import requests

import ai
import koshalaya as kz

ROOT = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("KOSHA_STATE", ".kosha_state"))
TMP = Path(os.environ.get("KOSHA_TMP", ".kosha_tmp"))

SYSTEM = ("You read scanned pages of a printed Sanskrit/Ayurveda kosha (dictionary) and transcribe them faithfully into JSON. "
          "You never invent text and never 'correct' a word into a different word; if a letter is unreadable write ? in its place "
          "and lower the confidence. You do not translate. Reply with JSON only.")


def load_profile(name):
    if name.lower().startswith("http"):            # a link instead of a profile name: ad-hoc profile, give --first/--last
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower().rstrip("/").split("/")[-1])[:40].strip("-") or "adhoc"
        return {"_name": name, "id": "adhoc-" + slug, "name": name, "short_name": name, "url": name, "pdf_url": name,
                "source_status": "verify", "language_abbreviations": {}, "gram_abbreviations": {}, "reference_abbreviations": {}}
    f = ROOT / "kosha" / f"{name}.json"
    if not f.exists():
        sys.exit(f"profile not found: {f}")
    p = json.loads(f.read_text(encoding="utf-8"))
    p["_name"] = name
    for k in ("language_abbreviations", "gram_abbreviations", "reference_abbreviations"):
        p.setdefault(k, {})
    p.setdefault("short_name", p.get("name", name))
    return p


JOB_FIELDS = ('{_id, name, slug, url, workCode, credit, layout, pdfFirst, pdfLast, status, '
              '"langAbbr": langAbbr[]{label, lang}, "refAbbr": refAbbr[]{label, meaning}}')


def profile_from_job(d):
    """A `koshaJob` document (made by the review website's "Add kosha" tab) -> the same profile dict as a kosha/<name>.json file."""
    return {"_name": d["slug"], "_job": d["_id"], "id": d["slug"], "name": d["name"], "short_name": d["name"],
            "url": d["url"], "pdf_url": d["url"], "work_code": d.get("workCode") or "", "credit": d.get("credit") or "",
            "layout": d.get("layout") or "", "pdf_first": d.get("pdfFirst"), "pdf_last": d.get("pdfLast"), "source_status": "verify",
            "language_abbreviations": {a["label"]: a["lang"] for a in d.get("langAbbr") or [] if a.get("label") and a.get("lang")},
            "gram_abbreviations": {},
            "reference_abbreviations": {a["label"]: a["meaning"] for a in d.get("refAbbr") or [] if a.get("label") and a.get("meaning")}}


def report(prof, **fields):
    """Progress of an app-created kosha, shown in the review website (tab "Add kosha"). Never stops the job."""
    jid = prof.get("_job")
    if not jid:
        return
    run = os.environ.get("GITHUB_RUN_ID")
    if run:
        fields["lastRunUrl"] = f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{os.environ.get('GITHUB_REPOSITORY', '')}/actions/runs/{run}"
    fields["updatedAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    try:
        kz.koshalaya().mutate([{"patch": {"id": jid, "set": fields}}])
    except Exception as e:
        print(f"(progress not saved: {' '.join(str(e).split())[:120]})")


def pages_read(prof, r):
    return sum(1 for n in range(r[0], r[1] + 1) if (_out(prof) / f"p{n:04d}.json").exists())


def page_prompt(prof):
    ctx = {"book": prof.get("name"), "layout": prof.get("layout", ""), "language_abbreviations": prof["language_abbreviations"],
           "gram_abbreviations": list(prof["gram_abbreviations"].keys()), "reference_abbreviations": prof["reference_abbreviations"]}
    return (
        "Transcribe the dictionary entries on this page.\n\nABOUT THE BOOK:\n" + json.dumps(ctx, ensure_ascii=False, indent=1) + "\n\n"
        "OUTPUT: ONE JSON object {\"printed_page\": \"<page number(s) printed on the page, as printed, or ''>\", \"entries\": [ENTRY, ...]}.\n"
        "ENTRY = {\n"
        "  \"headword\": the bold word that starts the entry, in Devanagari, without the trailing danda or numbering,\n"
        "  \"gram\": grammatical abbreviation printed right after the headword (e.g. gender), as printed, or \"\",\n"
        "  \"refs\": [references into the base text, each as printed, e.g. \"सू. ६\" (abbreviation + chapter/verse numbers)],\n"
        "  \"explanation\": the Sanskrit explanation / quotation text of the entry, as printed, or \"\",\n"
        "  \"synonyms\": [Sanskrit synonyms that are listed as synonyms],\n"
        "  \"glosses\": [{\"label\": language label exactly as printed, \"lang\": best guess among mr, gu, hi, en, bn, ta, te, kn, ml, la or \"\" if unsure, "
        "\"words\": [the meanings]}]   (Latin botanical / zoological names in Latin script -> lang la; other Latin-script words -> lang en),\n"
        "  \"continued\": true if the entry starts at the top of the page as the continuation of an entry of the previous page (headword may then be \"\"), else false,\n"
        "  \"raw\": the complete printed text of the entry exactly as you read it,\n"
        "  \"conf\": high | medium | low\n}\n"
        "Rules: entries in reading order (if the image shows two pages side by side, read the LEFT page first, columns top to bottom); ignore running headers, "
        "page numbers, footers and 'Digitized by' lines; also ignore title pages, prefaces, contents, abbreviation lists and indexes (they are not dictionary entries); one ENTRY per headword; if the page has no dictionary entries return {\"printed_page\": \"\", \"entries\": []}.")


def resolve_url(url):
    m = re.search(r"archive\.org/(?:details|download)/([^/?#]+)", url)
    if m and not url.lower().split("?")[0].endswith(".pdf"):
        ident = m.group(1)
        meta = requests.get(f"https://archive.org/metadata/{ident}", timeout=60).json()
        pdfs = [f for f in meta.get("files", []) if f.get("name", "").lower().endswith(".pdf")]
        if not pdfs:
            sys.exit(f"archive.org item {ident} has no PDF file")
        pdfs.sort(key=lambda f: (f.get("source") != "original", "_text" in f["name"], -int(f.get("size") or 0)))
        return f"https://archive.org/download/{ident}/{requests.utils.quote(pdfs[0]['name'])}"
    return url


def fetch_pdf(url, dest):
    if dest.is_file() and dest.stat().st_size > 1000:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    direct = resolve_url(url)
    print(f"download: {direct}", flush=True)
    r = requests.get(direct, stream=True, timeout=120, headers={"User-Agent": "Mozilla/5.0 koshalaya-automation"})
    r.raise_for_status()
    tmp = dest.with_suffix(".part")
    with open(tmp, "wb") as f:
        for chunk in r.iter_content(1 << 20):
            f.write(chunk)
    if tmp.read_bytes()[:5] != b"%PDF-":
        tmp.unlink()
        sys.exit(f"{url} did not give a PDF (private or login page?)")
    tmp.replace(dest)
    print(f"download: {dest.stat().st_size / 1e6:.1f} MB")
    return dest


def _gate(prof, allow):
    if prof.get("source_status") == "restricted" and not allow:
        print(f"{prof['_name']}: source_status is 'restricted' (in copyright / no permission). Not imported.")
        return False
    return True


def _range(prof, a):
    first, last = a.first or prof.get("pdf_first"), a.last or prof.get("pdf_last")
    if not first or not last:
        print(f"{prof['_name']}: set pdf_first and pdf_last in kosha/{prof['_name']}.json (PDF page numbers of the dictionary part), or pass --first/--last.")
        return None
    return int(first), int(last)


def _out(prof):
    d = STATE / prof["id"] / "out"
    d.mkdir(parents=True, exist_ok=True)
    return d


def cmd_status(prof, a):
    r = _range(prof, a)
    if r:
        done = sum(1 for n in range(r[0], r[1] + 1) if (_out(prof) / f"p{n:04d}.json").exists())
        print(f"{prof['_name']}: pages {r[0]}-{r[1]}: {done}/{r[1] - r[0] + 1} read")


def _check(obj):
    if not isinstance(obj, dict) or not isinstance(obj.get("entries"), list):
        raise ValueError("no 'entries' list")
    return obj


def ensure_range(prof, a):
    """No first/last page given: read the whole book (the AI skips title page, preface, abbreviation list and index by itself)."""
    if (a.first or prof.get("pdf_first")) and (a.last or prof.get("pdf_last")):
        return
    if not _gate(prof, a.allow_restricted):
        return
    import fitz
    pdf = fetch_pdf(prof.get("pdf_url") or prof["url"], TMP / f"{prof['id']}.pdf")
    n = fitz.open(str(pdf)).page_count
    prof["pdf_first"] = a.first or prof.get("pdf_first") or 1
    prof["pdf_last"] = a.last or prof.get("pdf_last") or n
    print(f"{prof['_name']}: no page range given, reading the whole book (pages {prof['pdf_first']}-{prof['pdf_last']})")
    report(prof, pdfFirst=int(prof["pdf_first"]), pdfLast=int(prof["pdf_last"]))


def cmd_read(prof, a):
    ensure_range(prof, a)
    r = _range(prof, a)
    if r:
        report(prof, status="reading", message="Reading pages", pagesTotal=r[1] - r[0] + 1, pagesRead=pages_read(prof, r))
    try:
        _read_pages(prof, a)
    except SystemExit as e:
        report(prof, status="error", message=str(e.code)[:300])
        raise
    except Exception as e:
        report(prof, status="error", message=" ".join(str(e).split())[:300])
        raise
    if r:
        n, total = pages_read(prof, r), r[1] - r[0] + 1
        report(prof, status="reading", pagesRead=n, message=("Every page is read; writing the drafts" if n >= total else f"{n} of {total} pages read; the next run continues"))


def _read_pages(prof, a):
    if not _gate(prof, a.allow_restricted):
        return
    r = _range(prof, a)
    if not r:
        return
    out = _out(prof)
    todo = [n for n in range(r[0], r[1] + 1) if not (out / f"p{n:04d}.json").exists()]
    todo = todo[:(a.max_pages or int(os.environ.get("KOSHA_MAX_PAGES_PER_RUN") or 150))]
    if not todo:
        print(f"{prof['_name']}: every page is read")
        return
    import fitz
    pdf = fetch_pdf(prof.get("pdf_url") or prof["url"], TMP / f"{prof['id']}.pdf")
    first_model = kz.E("KOSHA_MODEL") or kz.E("GEMINI_MODEL")
    chain = [first_model, kz.E("GEMINI_MODEL")] + [m.strip() for m in kz.E("GEMINI_FALLBACK_MODELS").split(",") if m.strip()]
    pool = ai.Pool(models=chain)
    doc = fitz.open(str(pdf))
    prompt, ok = page_prompt(prof), 0
    for n in todo:
        if n > len(doc):
            print(f"page {n} is beyond the end of the PDF ({len(doc)} pages)")
            break
        raw = doc[n - 1].get_pixmap(dpi=int(os.environ.get("KOSHA_DPI", "150"))).tobytes("jpeg", jpg_quality=85)
        try:
            data = pool.ask(SYSTEM, prompt, image=raw, mime="image/jpeg", validate=_check)
        except ai.Exhausted as e:
            if "no working API key" in str(e):
                print("::error::Google rejected every key in GEMINI_API_KEYS. Replace the secret; see the XX lines above.")
            print(f"stopped at page {n}: {e} (the next run continues here)")
            break
        except RuntimeError as e:
            print(f"page {n}: {e}; tried again next run")
            continue
        data["leaf"] = n
        tmp = out / f"p{n:04d}.tmp"
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(out / f"p{n:04d}.json")
        ok += 1
        print(f"page {n}: {len(data['entries'])} entries", flush=True)
    print(f"{prof['_name']}: {ok} pages read in this run")


def _norm_label(s):
    return re.sub(r"[\s.\-\u2013\u2014:]+", "", str(s or "")).strip()


def _headword(s):
    t = kz.nfc(s)
    t = re.sub(r"[\s|।॥,;:.\-\u2013\u2014\d\u0966-\u096F]+$", "", t)
    t = re.sub(r"^[\s|।॥\-\u2013\u2014]+", "", t)
    parts = [x.strip() for x in re.split(r"[,/]", t) if x.strip()]
    return (parts[0], parts[1:]) if parts else ("", [])


def cmd_drafts(prof, a):
    if not _gate(prof, a.allow_restricted):
        return
    r = _range(prof, a)
    if not r:
        return
    files = [_out(prof) / f"p{n:04d}.json" for n in range(r[0], r[1] + 1)]
    missing = [f.name for f in files if not f.exists()]
    if missing and not a.partial:
        print(f"{prof['_name']}: {len(missing)} pages are not read yet; drafts are written when every page is read (or use --partial).")
        return
    lang_map = {_norm_label(k): v for k, v in prof["language_abbreviations"].items()}
    gram_map = {_norm_label(k): v for k, v in prof["gram_abbreviations"].items()}
    src_name = prof["short_name"]
    merged = []
    for f in files:
        if not f.exists():
            continue
        d = json.loads(f.read_text(encoding="utf-8"))
        page = d.get("printed_page") or f"leaf {d.get('leaf')}"
        for e in d.get("entries") or []:
            if not isinstance(e, dict):
                continue
            e = dict(e, _pages=[page])
            hw = str(e.get("headword") or "").strip()
            if e.get("continued") and merged and (not hw or kz.nfc(hw) == merged[-1].get("headword")):
                m = merged[-1]
                m["explanation"] = (str(m.get("explanation") or "") + " " + str(e.get("explanation") or "")).strip()
                for k in ("refs", "synonyms", "glosses"):
                    m[k] = (m.get(k) or []) + (e.get(k) or [])
                m["raw"] = (str(m.get("raw") or "") + "\n" + str(e.get("raw") or "")).strip()
                m["_pages"].append(page)
                continue
            merged.append(e)
    groups, bad = collections.OrderedDict(), 0
    for e in merged:
        hw, alts = _headword(e.get("headword"))
        if not hw or len(hw) > 40 or "?" in hw or not re.search(r"[\u0900-\u097F]", hw):
            bad += 1
            continue
        e["headword"], e["_alts"] = hw, alts
        groups.setdefault(hw, []).append(e)
    kosh = kz.koshalaya()
    lk = kz.Lookup(kosh)
    lk.probe()
    if not lk.enabled:
        print("Koshalaya lookup is off (check KOSHALAYA_PROJECT_ID / KOSHALAYA_TOKEN); no drafts written.")
        return
    heads = list(groups)
    for i in range(0, len(heads), 100):
        lk.lookup(heads[i:i + 100])
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    docs, stats = [], collections.Counter()
    for hw, items in groups.items():
        hits = lk.hits(hw)
        ids = {h["entryId"] for h in hits}
        if len(ids) > 1:
            stats["ambiguous_homonym_skipped"] += 1
            continue
        senses, vy, syns, refs, trs, raws, alts = [], [], [], [], {}, [], []
        pos = linga = ""
        for e in items:
            page = ", ".join(dict.fromkeys(e["_pages"]))
            src = f"{src_name}, p. {page}"
            alts += [x for x in e["_alts"] if x not in alts]
            g = gram_map.get(_norm_label(e.get("gram")))
            if g and not pos:
                pos, linga = g.get("pos", ""), g.get("linga", "")
            tr = {}
            for gl in e.get("glosses") or []:
                if not isinstance(gl, dict):
                    continue
                lang = str(gl.get("lang") or "").strip().lower() or lang_map.get(_norm_label(gl.get("label")), "")
                words = kz.strlist(gl.get("words"), maxn=10, maxlen=120)
                if not words or (lang not in kz.LANG_NAMES and lang not in ("la", "sa")):
                    continue
                tr.setdefault(lang, [])
                tr[lang] += [w for w in words if w not in tr[lang]]
            if tr:
                senses.append({"domain": "ayurveda", "source": src, "translations": tr})
                for lg, ws in tr.items():
                    trs.setdefault(lg, [])
                    trs[lg] += [w for w in ws if w not in trs[lg]]
            ex = " ".join(str(e.get("explanation") or "").split())
            if ex:
                vy.append({"text": ex[:3000], "author": prof.get("credit", ""), "source": src})
            for s in kz.strlist(e.get("synonyms"), maxn=20, maxlen=60):
                syns.append({"word": kz.nfc(s), "source": src, "citation": f"p. {page}"})
            for rf in kz.strlist(e.get("refs"), maxn=20, maxlen=60):
                refs.append({"work": prof.get("work_code", ""), "citation": rf, "role": "usage", "note": src})
            if e.get("raw"):
                raws.append({"page": page, "text": str(e["raw"])[:1500]})
        entry = {"senses": senses, "vyakhya": vy, "synonyms": syns, "references": refs, "tags": ["kosha-import", prof["id"]]}
        if not hits:
            entry.update({"pos": pos, "linga": linga, "translations": trs, "alt_spellings": alts,
                          "note": f"Imported from {src_name} (page images read automatically). Verify against the printed book."})
        entry = {k: v for k, v in entry.items() if v not in ("", [], {})}
        if not (senses or vy or syns or refs):
            stats["empty_skipped"] += 1
            continue
        doc = {"_id": kz.draft_id(hw, prof["id"]), "_type": kz.DRAFT_TYPE, "kind": "add" if hits else "new", "status": "pending", "lemma": hw,
               "entry": entry, "timesUsed": 0, "source": src_name, "kosha": prof["id"], "rawText": raws, "createdAt": now}
        if hits:
            doc["entryId"] = next(iter(ids))
        docs.append(doc)
        stats[doc["kind"]] += 1
    outfile = f"kosha_drafts_{prof['id']}.json"
    Path(outfile).write_text(json.dumps(docs, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{prof['_name']}: headwords {len(groups)} (unusable {bad}); drafts new {stats['new']}, add-to-existing {stats['add']}, "
          f"skipped {dict((k, v) for k, v in stats.items() if k.endswith('skipped'))} -> {outfile}")
    if docs and kosh.tok:
        kosh.mutate([{"createIfNotExists": d} for d in docs])
        print(f"{len(docs)} drafts written to Koshalaya (review them on the review website)")
    elif docs:
        print("KOSHALAYA_TOKEN is not set: drafts were only saved in the file above.")
    report(prof, status="drafts_ready" if docs else "error", draftsNew=stats["new"], draftsAdd=stats["add"], headwords=len(groups),
           message=(f"{len(docs)} drafts are waiting in the Glossary tab" if docs else "No drafts could be made from the pages that were read (check the page range and the book's layout)"))


def cmd_auto(a):
    kosh = kz.koshalaya()
    profs = []
    if a.job:
        d = kosh.query('*[_type == "koshaJob" && slug == $s][0]' + JOB_FIELDS, {"s": a.job})
        if not d:
            sys.exit(f"kosha job {a.job} not found in Koshalaya")
        profs.append(profile_from_job(d))
    elif a.profile:
        profs.append(load_profile(a.profile))
    else:
        lst = ROOT / "kosha" / "enabled.txt"
        if lst.exists():
            profs += [load_profile(x.strip()) for x in lst.read_text(encoding="utf-8").splitlines() if x.strip() and not x.strip().startswith("#")]
        if kosh.enabled:
            try:
                profs += [profile_from_job(d) for d in kosh.query('*[_type == "koshaJob" && status in ["queued", "reading"]]' + JOB_FIELDS) or []]
            except Exception as e:
                print(f"(could not list the koshas added in the review website: {' '.join(str(e).split())[:120]})")
    if not profs:
        print("nothing to do: no kosha in kosha/enabled.txt and none waiting in the review website.")
        return
    for prof in profs:
        try:
            cmd_read(prof, a)
            cmd_drafts(prof, a)
        except SystemExit as e:
            print(f"{prof['_name']}: {e}")
        except Exception as e:
            print(f"{prof['_name']}: stopped ({' '.join(str(e).split())[:200]})")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("cmd", choices=["status", "read", "drafts", "auto"])
    ap.add_argument("--profile", default="", help="a profile NAME (file in kosha/) or an archive.org / PDF link")
    ap.add_argument("--job", default="", help="a kosha added in the review website (its slug)")
    ap.add_argument("--first", type=int, default=0)
    ap.add_argument("--last", type=int, default=0)
    ap.add_argument("--max-pages", type=int, default=0)
    ap.add_argument("--partial", action="store_true", help="drafts: also when some pages are not read yet")
    ap.add_argument("--allow-restricted", action="store_true")
    a = ap.parse_args()
    if a.cmd == "auto":
        cmd_auto(a)
        return 0
    if not a.profile:
        sys.exit("--profile NAME is required")
    prof = load_profile(a.profile)
    {"status": cmd_status, "read": cmd_read, "drafts": cmd_drafts}[a.cmd](prof, a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
