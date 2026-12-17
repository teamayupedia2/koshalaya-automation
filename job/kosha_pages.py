#!/usr/bin/env python3
"""Kosha import: a SCANNED dictionary (kosha) PDF -> the AI reads the pages -> review drafts in Koshalaya, a few pages at a time.

  python job/kosha_pages.py status --profile NAME
  python job/kosha_pages.py run    --profile NAME [--first 79 --last 84] [--max-pages 5]
  python job/kosha_pages.py auto   [--job SLUG | --profile NAME]   (no argument: every unfinished kosha)

How progress is kept (nothing depends on the GitHub cache):
  * every kosha has a `koshaJob` document in Koshalaya: `nextPage` = the first page not done yet. A page is read by the AI once, ever.
  * every KOSHA_CHECKPOINT_PAGES pages (default 20) the drafts of those pages are written to Koshalaya and `nextPage` moves on.
    A run that is stopped, cancelled, out of quota or timed out loses at most the pages after its last checkpoint.
  * the last entry of a checkpoint is held back (`carry`, saved in the job document) because it may continue on the next page.
  * a draft's id contains the headword and the page it starts on, so running a page again never makes a second draft.
  * pages already read into the GitHub cache by an older run are reused (not read again).
Profiles: kosha/<name>.json, or a koshaJob made in the review website ("Add kosha"). A headword Koshalaya already has only GAINS items.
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
    if name.lower().startswith("http"):            # a link instead of a profile name: ad-hoc profile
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


JOB_FIELDS = ('{_id, name, slug, url, workCode, credit, layout, cacheTag, pdfFirst, pdfLast, status, priority, '
              '"langAbbr": langAbbr[]{label, lang}, "refAbbr": refAbbr[]{label, meaning}, "gramAbbr": gramAbbr[]{label, pos, linga}}')


def profile_from_job(d):
    """A `koshaJob` document (made by the review website's "Add kosha" tab) -> the same profile dict as a kosha/<name>.json file."""
    return {"_name": d["slug"], "_job": d["_id"], "id": d["slug"], "name": d["name"], "short_name": d["name"],
            "url": d["url"], "pdf_url": d["url"], "work_code": d.get("workCode") or "", "credit": d.get("credit") or "",
            "layout": d.get("layout") or "", "cache_tag": d.get("cacheTag") or "", "pdf_first": d.get("pdfFirst"), "pdf_last": d.get("pdfLast"), "_priority": d.get("priority") or 0, "source_status": "verify",
            "language_abbreviations": {a["label"]: a["lang"] for a in d.get("langAbbr") or [] if a.get("label") and a.get("lang")},
            "gram_abbreviations": {a["label"]: {k: a[k] for k in ("pos", "linga") if a.get(k)} for a in d.get("gramAbbr") or [] if a.get("label")},
            "reference_abbreviations": {a["label"]: a["meaning"] for a in d.get("refAbbr") or [] if a.get("label") and a.get("meaning")}}


def _count_ai(kosh, n):
    """Pages sent to the AI today (UTC); the website shows it next to "My koshas"."""
    if n <= 0:
        return
    day = time.strftime("%Y-%m-%d", time.gmtime())
    try:
        cur = kosh.query('*[_id == "koshaQuotaDay"][0]{day, pages}') or {}
        pages = (int(cur.get("pages") or 0) if cur.get("day") == day else 0) + n
        kosh.mutate([{"createOrReplace": {"_id": "koshaQuotaDay", "_type": "koshaQuotaDay", "day": day, "pages": pages}}])
    except Exception as e:
        print(f"(page counter not saved: {' '.join(str(e).split())[:100]})")


def _notify(text):
    """Optional Telegram message. Set the repository secrets TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID; without them nothing happens."""
    tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not (tok and chat):
        return
    try:
        import urllib.parse, urllib.request
        body = urllib.parse.urlencode({"chat_id": chat, "text": str(text)[:3500]}).encode()
        urllib.request.urlopen(urllib.request.Request(f"https://api.telegram.org/bot{tok}/sendMessage", data=body), timeout=15).read()
    except Exception as e:
        print(f"(notification not sent: {' '.join(str(e).split())[:120]})")


def _halted(kosh, prof):
    """'paused' / 'stopped' when a reviewer pressed Pause / Stop on the website (else ''). Never raises."""
    try:
        cur = kosh.query('*[_id == $id][0].status', {"id": prof["_job"]})
    except Exception:
        return ""
    return cur if cur in ("paused", "stopped") else ""


def report(prof, unset=None, **fields):
    """Progress of a kosha, shown in the review website (tab "Add kosha"). Never stops the job."""
    jid = prof.get("_job")
    if not jid:
        return
    run = os.environ.get("GITHUB_RUN_ID")
    if run:
        fields["lastRunUrl"] = f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{os.environ.get('GITHUB_REPOSITORY', '')}/actions/runs/{run}"
    fields["updatedAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    patch = {"id": jid, "set": fields}
    if unset:
        patch["unset"] = unset
    try:
        kz.koshalaya().mutate([{"patch": patch}])
    except Exception as e:
        print(f"(progress not saved: {' '.join(str(e).split())[:120]})")


def page_prompt(prof, main_head=""):
    ctx = {"book": prof.get("name"), "layout": prof.get("layout", ""), "language_abbreviations": prof["language_abbreviations"],
           "gram_abbreviations": list(prof["gram_abbreviations"].keys()), "reference_abbreviations": prof["reference_abbreviations"],
           "main_headword_at_top_of_page": main_head}
    return (
        "Transcribe the dictionary entries on this page.\n\nABOUT THE BOOK:\n" + json.dumps(ctx, ensure_ascii=False, indent=1) + "\n\n"
        "OUTPUT: ONE JSON object {\"printed_page\": \"<page number(s) printed on the page, as printed, or ''>\", \"entries\": [ENTRY, ...]}.\n"
        "ENTRY = {\n"
        "  \"printed\": the headword EXACTLY as printed, with any leading dash and any parentheses (a leading dash means: the main headword above is repeated here),\n"
        "  \"sub\": true if the printed headword starts with a dash (a compound / sub-entry of the main headword), else false,\n"
        "  \"main_headword\": the MAIN headword this entry hangs under (a normal entry: its own headword; a dash entry: the main headword above it; "
        "main_headword_at_top_of_page in ABOUT THE BOOK is the one in force when this page starts), brackets removed,\n"
        "  \"headword\": the COMPLETE word in Devanagari, no trailing danda or numbering. For a dash entry join main headword + printed part into ONE word "
        "(main अङ्गुलि + printed –दाह gives अङ्गुलिदाह). Letters printed in parentheses belong to the word: write them without the brackets,\n"
        "  \"variants\": [other forms, e.g. the word without the parenthesised part],\n"
        "  \"subject\": the subject label printed after the grammar abbreviation (like शारीर०, रोगलक्षण०, वनस्पति०, स्थानविशेषः), or \"\",\n"
        "  \"gram\": grammatical abbreviation printed right after the headword (e.g. gender), as printed, or \"\",\n"
        "  \"refs\": [references into the base text, each as printed, e.g. \"सू. ६\" (abbreviation + chapter/verse numbers)],\n"
        "  \"explanations\": [{\"author\": the authority this passage is attributed to, in Devanagari as printed (like वैजयन्ती, हेमाद्रि, चन्द्रनन्दन; usually written "
        "'इति X' after the passage), or \"\" for the book's own wording; \"text\": the passage exactly as printed, without the 'इति X' ending}]  "
        "(one item per authority, in printed order),\n"
        "  \"synonyms\": [Sanskrit synonyms that are listed as synonyms],\n"
        "  \"glosses\": [{\"label\": language label exactly as printed, \"lang\": the ISO 639 code of the language, lowercase, 2 or 3 letters, for ANY language (e.g. mr, gu, hi, en, bn, ta, te, kn, ml, si for Sinhala, pi for Pali, la for Latin names): work it out from the label and the script, \"\" only if truly unsure, "
        "\"words\": [the meanings]}]   (Latin botanical / zoological names in Latin script -> lang la; other Latin-script words -> lang en),\n"
        "  \"continued\": true if the entry starts at the top of the page as the continuation of an entry of the previous page (headword may then be \"\"), else false,\n"
        "  \"raw\": the complete printed text of the entry exactly as you read it,\n"
        "  \"conf\": high | medium | low\n}\n"
        "Rules: entries in reading order (if the image shows two pages side by side, read the LEFT page first; inside a page read the whole LEFT column "
        "top to bottom, then the whole RIGHT column); ignore running headers, "
        "the footer line (book abbreviation + page number, like 'आ. को. ३'), "
        "and treat text printed after the Sanskrit explanation WITHOUT a language label as a meaning in the book's translation language (see layout): put it in glosses with label \"\" "
        "and that language code, a short definition may be ONE item of words; "
        "page numbers, footers and 'Digitized by' lines; also ignore title pages, prefaces, contents, abbreviation lists and indexes (they are not dictionary entries); "
        "one ENTRY per headword; if the page has no dictionary entries return {\"printed_page\": \"\", \"entries\": []}.")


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
        return None
    return int(first), int(last)


def _out(prof):
    d = STATE / prof["id"] / ("out-" + prof["cache_tag"] if prof.get("cache_tag") else "out")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _check(obj):
    if not isinstance(obj, dict) or not isinstance(obj.get("entries"), list):
        raise ValueError("no 'entries' list")
    return obj


def ensure_range(prof, a):
    """No first/last page given: read the whole book (the AI skips title page, preface, abbreviation list and index by itself)."""
    if (a.first or prof.get("pdf_first")) and (a.last or prof.get("pdf_last")):
        return
    import fitz
    pdf = fetch_pdf(prof.get("pdf_url") or prof["url"], TMP / f"{prof['id']}.pdf")
    n = fitz.open(str(pdf)).page_count
    prof["pdf_first"] = a.first or prof.get("pdf_first") or 1
    prof["pdf_last"] = a.last or prof.get("pdf_last") or n
    print(f"{prof['_name']}: no page range given, reading the whole book (pages {prof['pdf_first']}-{prof['pdf_last']})")
    report(prof, pdfFirst=int(prof["pdf_first"]), pdfLast=int(prof["pdf_last"]))


def ensure_job(prof, r):
    """Koshas that come from a profile file / link get a koshaJob document too, so their progress is kept in Koshalaya."""
    if prof.get("_job"):
        return
    jid = f"koshaJob-{prof['id']}"
    prof["_job"] = jid
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    keep = {"layout": prof.get("layout") or "", "workCode": prof.get("work_code") or "", "credit": prof.get("credit") or "",
            "langAbbr": [{"label": k, "lang": v} for k, v in prof["language_abbreviations"].items()],
            "refAbbr": [{"label": k, "meaning": v} for k, v in prof["reference_abbreviations"].items()],
            "gramAbbr": [dict({"label": k}, **{x: y for x, y in v.items() if x in ("pos", "linga")}) for k, v in prof["gram_abbreviations"].items()]}
    kz.koshalaya().mutate([
        {"createIfNotExists": {"_id": jid, "_type": "koshaJob", "slug": prof["id"], "name": prof.get("name") or prof["id"],
                               "url": prof.get("url") or prof.get("pdf_url") or "", "pdfFirst": r[0], "pdfLast": r[1],
                               "status": "queued", "requestedBy": "repository profile", "requestedAt": now, "updatedAt": now}},
        {"patch": {"id": jid, "set": keep}}])   # also refreshes the abbreviations when the profile file is edited

def _norm_label(s):
    return re.sub(r"[\s.\-\u2013\u2014:]+", "", str(s or "")).strip()


def _headword(s):
    t = kz.nfc(s)
    t = re.sub(r"[\s|।॥,;:.\-\u2013\u2014\d\u0966-\u096F]+$", "", t)
    t = re.sub(r"^[\s|।॥\-\u2013\u2014]+", "", t)
    parts = [x.strip() for x in re.split(r"[,/]", t) if x.strip()]
    return (parts[0], parts[1:]) if parts else ("", [])


GRAM_TOKENS = {"पु": "m", "पुं": "m", "स्त्री": "f", "न": "n", "नपुं": "n", "वि": "adj", "त्रि": "adj", "अव्य": "ind",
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


def merge_entries(carry, pages):
    """Page results (+ the held-back last entry of the previous checkpoint) -> entries in book order, continuations joined."""
    merged = [carry] if carry else []
    for d in pages:
        page = d.get("printed_page") or f"leaf {d.get('leaf')}"
        for e in d.get("entries") or []:
            if not isinstance(e, dict):
                continue
            e = dict(e, _pages=[page], _leaf0=d.get("leaf"))
            hw = str(e.get("headword") or "").strip()
            if e.get("continued") and merged and (not hw or kz.nfc(hw) == merged[-1].get("headword")):
                m = merged[-1]
                m["explanation"] = (str(m.get("explanation") or "") + " " + str(e.get("explanation") or "")).strip()
                for k in ("refs", "synonyms", "glosses", "explanations"):
                    m[k] = (m.get(k) or []) + (e.get(k) or [])
                m["raw"] = (str(m.get("raw") or "") + "\n" + str(e.get("raw") or "")).strip()
                m["_pages"].append(page)
                continue
            merged.append(e)
    return merged


def build_drafts(prof, merged, lk):
    """Entries -> glossaryDraft documents (new term, or items to ADD to a term Koshalaya has). Returns (docs, stats)."""
    lang_map = {_norm_label(k): v for k, v in prof["language_abbreviations"].items()}
    gram_map = {_norm_label(k): v for k, v in prof["gram_abbreviations"].items()}
    src_name = prof["short_name"]
    default_lang = guess_default_lang(prof.get("layout"))
    groups, stats = collections.OrderedDict(), collections.Counter()
    for e in merged:
        hw, alts = _headword2(e)
        if not hw or len(hw) > 40 or "?" in hw or not re.search(r"[\u0900-\u097F]", hw):
            stats["unusable_headword_skipped"] += 1
            continue
        e["headword"], e["_alts"] = hw, alts
        groups.setdefault(hw, []).append(e)
    heads = list(groups)
    for i in range(0, len(heads), 100):
        lk.lookup(heads[i:i + 100])
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    docs = []
    for hw, items in groups.items():
        hits = lk.hits(hw)
        ids = {h["entryId"] for h in hits}
        if len(ids) > 1:
            stats["ambiguous_homonym_skipped"] += 1
            continue
        senses, vy, syns, refs, trs, raws, alts = [], [], [], [], {}, [], []
        unplaced = []
        pos = linga = ""
        for e in items:
            page = ", ".join(dict.fromkeys(e["_pages"]))
            src = f"{src_name}, p. {page}"
            alts += [x for x in e["_alts"] if x not in alts]
            g = gram_info(e.get("gram"), gram_map)
            if g and not pos:
                pos, linga = g.get("pos", ""), g.get("linga", "")
            tr, dvy = {}, []
            for gl in e.get("glosses") or []:
                if not isinstance(gl, dict):
                    continue
                lang = lang_code(gl.get("lang")) or lang_code(lang_map.get(_norm_label(gl.get("label")), "")) or default_lang
                texts = gl.get("words")
                texts = [texts] if isinstance(texts, str) else (texts if isinstance(texts, list) else [])
                texts = [" ".join(str(w).split()) for w in texts if str(w).strip()]
                defs = [x for x in texts if len(x.split()) > DEF_WORDS]
                for x in defs:
                    dvy.append({"text": x[:3000], "author": prof.get("credit", ""), "source": f"{src} ({kz.LANG_NAMES.get(lang, lang or 'translation')} definition)"})
                words = kz.strlist([x for x in texts if x not in defs], maxn=10, maxlen=120)
                if not words:
                    continue
                if not lang:
                    unplaced.append(f"{gl.get('label') or '?'}: {', '.join(words)}")
                    continue
                tr.setdefault(lang, [])
                tr[lang] += [w for w in words if w not in tr[lang]]
            if tr:
                senses.append({"domain": "ayurveda", "source": src, "translations": tr})
                for lg, ws in tr.items():
                    trs.setdefault(lg, [])
                    trs[lg] += [w for w in ws if w not in trs[lg]]
            exs = [(" ".join(str(x.get("text") or "").split()), " ".join(str(x.get("author") or "").split()))
                   for x in (e.get("explanations") or []) if isinstance(x, dict)]
            exs = [(t, au) for t, au in exs if t]
            if not exs:                                      # a page read before 'explanations' existed
                ex = " ".join(str(e.get("explanation") or "").split())
                exs = [(ex, "")] if ex else []
            for t, au in exs:
                vy.append({"text": t[:3000], "author": au[:80] or prof.get("credit", ""), "source": src})
            for x in dvy:
                if x not in vy:
                    vy.append(x)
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
        if unplaced:
            entry["note"] = (str(entry.get("note") or "") + " Meanings whose language was not recognised: " + "; ".join(unplaced)).strip()
        entry = {k: v for k, v in entry.items() if v not in ("", [], {})}
        if not (senses or vy or syns or refs):
            stats["empty_skipped"] += 1
            continue
        doc = {"_id": kz.draft_id(hw, f"{prof['id']}|{items[0].get('_leaf0')}"), "_type": kz.DRAFT_TYPE, "kind": "add" if hits else "new",
               "status": "pending", "lemma": hw, "entry": entry, "timesUsed": 0, "source": src_name, "kosha": prof["id"],
               "rawText": raws, "createdAt": now, "printed": kz.nfc(items[0].get("printed"))[:80], "subject": kz.nfc(items[0].get("subject"))[:60],
               "subOf": kz.nfc(items[0].get("main_headword"))[:60] if items[0].get("sub") else ""}
        if hits:
            doc["entryId"] = next(iter(ids))
        docs.append(doc)
        stats[doc["kind"]] += 1
    return docs, stats


DEF_WORDS = int(os.environ.get("KOSHA_DEFINITION_WORDS") or 4)      # a printed meaning longer than this many words is a definition
DASHES = "\u2013\u2014-"


def _plain(s):
    return re.sub(r"\s+", "", re.sub(r"[()]", "", kz.nfc(s)))


def _lead_dash(s):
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


CHUNK = 25          # pages per koshaPageChunk document: 1,779 pages = 72 documents instead of 1,779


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


def cmd_rebuild(a):
    """Drafts of a kosha rebuilt from its saved pages (no PDF, no AI). Drafts you already approved / rejected / exported stay as they are."""
    if not a.job:
        sys.exit("rebuild needs --job SLUG")
    kosh = kz.koshalaya()
    d = kosh.query('*[_type == "koshaJob" && slug == $s][0]' + JOB_FIELDS, {"s": a.job})
    if not d:
        sys.exit(f"kosha job {a.job} not found in Koshalaya")
    prof = profile_from_job(d)
    pack_old_pages(kosh, prof)                      # frees the old one-page documents
    import_cached_pages(kosh, prof)                 # pages an older run kept only in the GitHub cache
    pages = load_pages(kosh, prof["id"])
    if not pages:
        sys.exit("no saved pages and no cached pages for this kosha. The pages it read earlier are gone (the GitHub cache expired). "
                 "Run 'Kosha fix' with reread for this kosha, then 'Kosha import': the AI reads the pages again and they are saved (packed) this time.")
    print(f"{len(pages)} saved pages (pages {pages[0].get('leaf')}-{pages[-1].get('leaf')})")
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


LANG_CODE = re.compile(r"^[a-z]{2,3}$")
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


def cmd_run(prof, a):
    if not _gate(prof, a.allow_restricted):
        return
    try:
        _run(prof, a)
    except SystemExit as e:
        report(prof, status="error", message=str(e.code)[:300])
        _notify(f"❌ {prof['_name']}: {str(e.code)[:300]}")
        raise
    except Exception as e:
        report(prof, status="error", message=" ".join(str(e).split())[:300])
        _notify(f"❌ {prof['_name']}: {' '.join(str(e).split())[:300]}")
        raise


ST_FIELDS = "{nextPage, carry, skippedPages, draftsNew, draftsAdd, mainHead, retryPages, rereadFrom, rereadTo}"


def _prepare_reread(prof, kosh, st, first, last):
    """Read pages again (from the website): forget the saved readings of those pages, remove their drafts that are still
    in To review, and continue reading from the first of them (later pages come from the saved readings, no AI)."""
    lo, hi = max(first, int(st.get("rereadFrom") or first)), min(last, int(st.get("rereadTo") or last))
    out = _out(prof)
    for p in range(lo, hi + 1):
        f = out / f"p{p:04d}.json"
        if f.exists():
            f.unlink()
    kosh.mutate([{"delete": {"query": '*[_type == "' + kz.DRAFT_TYPE + '" && kosha == $k && status == "pending" && rawText[0].page >= $a && rawText[0].page <= $b]',
                             "params": {"k": prof["id"], "a": lo, "b": hi}}}])
    nxt = min(int(st.get("nextPage") or first), lo)
    skipped = [x for x in (st.get("skippedPages") or []) if not (lo <= int(x) <= hi)]
    kosh.mutate([{"patch": {"id": prof["_job"], "set": {"nextPage": nxt, "pagesRead": nxt - first, "skippedPages": skipped},
                            "unset": ["rereadFrom", "rereadTo", "carry"]}}])
    print(f"{prof['_name']}: pages {lo}-{hi} will be read again")
    return kosh.query('*[_id == $id][0]' + ST_FIELDS, {"id": prof["_job"]}) or {}


def _retry_skipped(prof, kosh, st, first, last):
    """Read again only the pages the AI skipped earlier (button "Re-read N skipped pages" on the website)."""
    todo = sorted({int(x) for x in (st.get("retryPages") or [])})
    next_page = int(st.get("nextPage") or first)
    total = last - first + 1
    out, lazy = _out(prof), {"main": st.get("mainHead") or ""}
    lk = kz.Lookup(kosh)
    lk.probe()
    if not lk.enabled:
        sys.exit("Koshalaya lookup is off (check KOSHALAYA_PROJECT_ID / KOSHALAYA_TOKEN)")
    report(prof, status="reading", message=f"Re-reading {len(todo)} skipped pages", pagesTotal=total)
    import fitz
    doc = fitz.open(str(fetch_pdf(prof.get("pdf_url") or prof["url"], TMP / f"{prof['id']}.pdf")))
    chain = [kz.E("KOSHA_MODEL") or kz.E("GEMINI_MODEL")] + [m.strip() for m in (kz.E("KOSHA_FALLBACK_MODELS") or kz.E("GEMINI_FALLBACK_MODELS")).split(",") if m.strip()]
    pool = ai.Pool(models=chain)
    hidden = bool(kosh.query('*[_id == $id][0].hidden', {"id": prof["_job"]}))
    still, new_n, add_n, note = [], 0, 0, ""
    for i, p in enumerate(todo):
        halt = _halted(kosh, prof)
        if halt:
            still.extend(todo[i:])
            note = f"{halt} by a reviewer"
            break
        try:
            if p > len(doc):
                raise IndexError(p)
            raw = doc[p - 1].get_pixmap(dpi=int(os.environ.get("KOSHA_DPI", "150"))).tobytes("jpeg", jpg_quality=85)
            data = pool.ask(SYSTEM, page_prompt(prof, lazy.get("main", "")), image=raw, mime="image/jpeg", validate=_check)
        except ai.Exhausted:
            still.extend(todo[i:])
            note = "the AI is out of quota or overloaded"
            break
        except Exception as e:
            print(f"page {p}: skipped again ({' '.join(str(e).split())[:120]})")
            still.append(p)
            continue
        data["leaf"] = p
        (out / f"p{p:04d}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        _track_main(lazy, data)
        docs, stats = build_drafts(prof, merge_entries(None, [data]), lk)
        store_pages(kosh, prof, [data])
        if docs:
            if hidden:
                for d in docs:
                    d["hidden"] = True
            kosh.mutate([{"createIfNotExists": d} for d in docs])
        new_n, add_n = new_n + stats["new"], add_n + stats["add"]
        print(f"page {p}: {len(data['entries'])} entries (re-read)", flush=True)
    cur = _halted(kosh, prof)
    status = cur or ("drafts_ready" if next_page > last else "reading")
    msg = f"{len(todo) - len(still)} of {len(todo)} skipped pages read again" + (f"; {len(still)} still skipped" if still else "") + (f" ({note})" if note else "")
    extra = {"quotaHitAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())} if note.startswith("the AI is out of quota") else {}
    report(prof, unset=["retryPages"], status=status, skippedPages=still, message=msg,
           draftsNew=int(st.get("draftsNew") or 0) + new_n, draftsAdd=int(st.get("draftsAdd") or 0) + add_n, **extra)
    print(f"{prof['_name']}: {msg}")


def _run(prof, a):
    kosh = kz.koshalaya()
    if not (kosh.enabled and kosh.tok):
        sys.exit("KOSHALAYA_PROJECT_ID and KOSHALAYA_TOKEN are required: progress and drafts are saved in Koshalaya.")
    ensure_range(prof, a)
    r = _range(prof, a)
    if not r:
        sys.exit(f"{prof['_name']}: no page range")
    ensure_job(prof, r)
    first, last = r
    total = last - first + 1
    st = kosh.query('*[_id == $id][0]{nextPage, carry, skippedPages, draftsNew, draftsAdd, mainHead, retryPages}', {"id": prof["_job"]}) or {}
    if st.get("rereadFrom"):                               # "Read pages again" was pressed in the settings of this book
        st = _prepare_reread(prof, kosh, st, first, last)
    if st.get("retryPages"):                              # "Re-read skipped pages" was pressed on the website
        _retry_skipped(prof, kosh, st, first, last)
        return
    nxt = max(int(st.get("nextPage") or first), first)
    if nxt > last:
        print(f"{prof['_name']}: every page is done")
        report(prof, status="drafts_ready", pagesRead=total, pagesTotal=total, message="Every page is read. The drafts are in the Glossary tab.")
        return
    carry = json.loads(st["carry"]) if st.get("carry") else None
    skipped = list(st.get("skippedPages") or [])
    cum_new, cum_add = int(st.get("draftsNew") or 0), int(st.get("draftsAdd") or 0)
    limit = a.max_pages or int(os.environ.get("KOSHA_MAX_PAGES_PER_RUN") or 150)
    chunk = max(1, int(os.environ.get("KOSHA_CHECKPOINT_PAGES") or 20))
    if _halted(kosh, prof):                              # paused / stopped while this run was waiting to start: do not flip it back to "reading"
        print(f"{prof['_name']}: {_halted(kosh, prof)} on the website, nothing to do in this run")
        return
    report(prof, status="reading", message="Reading pages", pagesTotal=total, pagesRead=nxt - first)
    lk = kz.Lookup(kosh)
    lk.probe()
    if not lk.enabled:
        sys.exit("Koshalaya lookup is off (check KOSHALAYA_PROJECT_ID / KOSHALAYA_TOKEN)")
    out, prompt, lazy = _out(prof), page_prompt(prof), {"main": st.get("mainHead") or ""}

    def ai_page(n):
        if "pool" not in lazy:
            import fitz
            lazy["doc"] = fitz.open(str(fetch_pdf(prof.get("pdf_url") or prof["url"], TMP / f"{prof['id']}.pdf")))
            chain = [kz.E("KOSHA_MODEL") or kz.E("GEMINI_MODEL")] + [m.strip() for m in (kz.E("KOSHA_FALLBACK_MODELS") or kz.E("GEMINI_FALLBACK_MODELS")).split(",") if m.strip()]
            lazy["pool"] = ai.Pool(models=chain)
        if n > len(lazy["doc"]):
            raise IndexError(n)
        raw = lazy["doc"][n - 1].get_pixmap(dpi=int(os.environ.get("KOSHA_DPI", "150"))).tobytes("jpeg", jpg_quality=85)
        return lazy["pool"].ask(SYSTEM, page_prompt(prof, lazy.get("main", "")), image=raw, mime="image/jpeg", validate=_check)

    done_to, ai_used, stopped, run_docs, n = nxt - 1, 0, "", [], nxt
    halt = ""
    counted = 0
    while n <= last and not stopped:
        main0 = lazy.get("main", "")
        pages, p = [], n
        while p <= min(last, n + chunk - 1):
            f = out / f"p{p:04d}.json"
            data = None
            if f.exists():                                   # read by an older run (GitHub cache): reuse
                try:
                    data = json.loads(f.read_text(encoding="utf-8"))
                except ValueError:
                    data = None
            if data is None:
                if ai_used >= limit:
                    stopped = "page limit of this run"
                    break
                halt = _halted(kosh, prof)                   # Pause / Stop pressed on the website: end the run before the next page
                if halt:
                    stopped = f"{halt} by a reviewer"
                    break
                ai_used += 1
                try:
                    data = ai_page(p)
                    data["leaf"] = p
                    tmp = out / f"p{p:04d}.tmp"
                    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                    tmp.replace(f)
                    print(f"page {p}: {len(data['entries'])} entries", flush=True)
                except ai.Exhausted as e:
                    stopped = f"the AI is out of quota or overloaded ({e})"
                    break
                except IndexError:
                    last, stopped = p - 1, "end of the PDF"
                    break
                except RuntimeError as e:
                    print(f"page {p}: skipped ({e})")
                    skipped.append(p)
                    data = {"leaf": p, "entries": []}
            _track_main(lazy, data)
            pages.append(data)
            done_to, p = p, p + 1
        if not pages:
            break
        finished = done_to >= last
        _m, _ch = upgrade_entries(pages, main0)
        if _ch:
            lazy["main"] = _m
        merged = merge_entries(carry, pages)
        carry = merged.pop() if (merged and not finished) else None      # may continue on the next page
        docs, stats = build_drafts(prof, merged, lk)
        store_pages(kosh, prof, pages)
        if docs:
            if kosh.query('*[_id == $id][0].hidden', {"id": prof["_job"]}):   # drafts of this kosha are hidden on the website
                for d in docs:
                    d["hidden"] = True
            kosh.mutate([{"createIfNotExists": d} for d in docs])
        cum_new, cum_add = cum_new + stats["new"], cum_add + stats["add"]
        run_docs += docs
        fields = {"nextPage": done_to + 1, "pagesRead": done_to - first + 1, "pagesTotal": total, "draftsNew": cum_new, "draftsAdd": cum_add,
                  "skippedPages": skipped, "status": "drafts_ready" if finished else "reading",
                  "message": ("Every page is read. The drafts are in the Glossary tab." if finished else
                              f"{done_to - first + 1} of {total} pages read; drafts so far are in the Glossary tab" + (f" (stopped: {stopped})" if stopped else "; the next run continues"))}
        fields["mainHead"] = lazy.get("main", "")
        if stopped.startswith("the AI is out of quota"):
            fields["quotaHitAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        if carry:
            fields["carry"] = json.dumps(carry, ensure_ascii=False)
        cur = halt or _halted(kosh, prof)
        if cur:                                               # paused / stopped on the website: keep the progress, end the run
            halt = cur
            fields["status"] = cur
            fields["message"] = f"{cur.capitalize()} after page {done_to}; progress and drafts so far are kept. Press Resume to continue."
            stopped = f"{cur} by a reviewer"
        report(prof, unset=None if carry else ["carry"], **fields)
        if finished:
            _notify(f"✅ {prof['_name']}: every page is read. The drafts are in the Glossary tab.")
        elif stopped.startswith("the AI is out of quota"):
            _notify(f"⏳ {prof['_name']}: the AI quota is used up after page {done_to}. The next daily run continues.")
        print(f"checkpoint: pages up to {done_to} done; {len(docs)} drafts written (new {stats['new']}, add {stats['add']}, "
              f"skipped {dict((k, v) for k, v in stats.items() if k.endswith('skipped'))})", flush=True)
        _count_ai(kosh, ai_used - counted)
        counted = ai_used
        n = done_to + 1
    if stopped and done_to < nxt:
        if halt:
            report(prof, status=halt, message=f"{halt.capitalize()} before the first page; progress is kept. Press Resume to continue.")
        else:
            report(prof, status="reading", message=f"Stopped before the first page: {stopped}. The next run continues.",
                   **({"quotaHitAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())} if stopped.startswith("the AI is out of quota") else {}))
    if run_docs:
        Path(f"kosha_drafts_{prof['id']}.json").write_text(json.dumps(run_docs, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{prof['_name']}: pages {nxt}-{done_to} done in this run ({ai_used} read by the AI){'; stopped: ' + stopped if stopped else ''}")


def cmd_status(prof, a):
    kosh = kz.koshalaya()
    d = kosh.query('*[_id == $id][0]{status, nextPage, pdfFirst, pdfLast, pagesRead, draftsNew, draftsAdd}', {"id": prof.get("_job") or f"koshaJob-{prof['id']}"}) if kosh.enabled else None
    print(f"{prof['_name']}: {d or 'not started yet'}")


def book_key(prof):
    """Same book = same archive.org item (or the same link)."""
    u = str(prof.get("url") or prof.get("pdf_url") or "")
    m = re.search(r"archive\.org/(?:details|download)/([^/?#]+)", u)
    return "book:" + (m.group(1) if m else u.rstrip("/").lower())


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
                profs += [profile_from_job(d) for d in kosh.query('*[_type == "koshaJob" && status in ["queued", "reading", "error"]]' + JOB_FIELDS) or []]
            except Exception as e:
                print(f"(could not list the koshas added in the review website: {' '.join(str(e).split())[:120]})")
    if not profs:
        print("nothing to do: no kosha in kosha/enabled.txt and none waiting in the review website.")
        return
    profs.sort(key=lambda x: -(x.get("_priority") or 0))     # High priority books first (stable: the rest keeps its order)
    seen = set()
    for prof in profs:
        key = book_key(prof)
        if prof["id"] in seen or key in seen:
            print(f"{prof['_name']}: skipped, the same book is already handled by another entry")
            continue
        seen.update({prof["id"], key})
        try:
            cmd_run(prof, a)
        except SystemExit as e:
            print(f"{prof['_name']}: {e}")
        except Exception as e:
            print(f"{prof['_name']}: stopped ({' '.join(str(e).split())[:200]})")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("cmd", choices=["status", "run", "auto", "rebuild"])
    ap.add_argument("--profile", default="", help="a profile NAME (file in kosha/) or an archive.org / PDF link")
    ap.add_argument("--job", default="", help="a kosha added in the review website (its slug)")
    ap.add_argument("--first", type=int, default=0)
    ap.add_argument("--last", type=int, default=0)
    ap.add_argument("--max-pages", type=int, default=0, help="at most this many pages read by the AI in this run")
    ap.add_argument("--allow-restricted", action="store_true")
    a = ap.parse_args()
    if a.cmd == "rebuild":
        cmd_rebuild(a)
        return 0
    if a.cmd == "auto":
        cmd_auto(a)
        return 0
    if not a.profile:
        sys.exit("--profile NAME is required")
    prof = load_profile(a.profile)
    {"status": cmd_status, "run": cmd_run}[a.cmd](prof, a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
