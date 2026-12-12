#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
kosha_import.py  --  add a SCANNED kosha (dictionary) from archive.org to Koshalaya (standard library only).

Works for the Ashtanga Hridaya Kosha (K. M. Vaidya, 1936) and, with another profile file, for any similar
headword-style kosha.  Needs gemini_glossary.py (same repo) and your sanskrit_glossary.py / dcs_verse_words.py.

Steps (see KOSHA.md)
  download   fetch the book PDF from archive.org           (profile: pdf_url)
  pages      cut chosen PDF pages into JPEG images         (needs `pdftoppm` from poppler)
  extract    Gemini READS each page image -> one JSON per page (headword, refs, explanation, glosses by language, raw text)
  show       look at what was read for one page (check it against the book!)
  build      join pages -> glossary PATCH files for `python sanskrit_glossary.py patch FILE --dry-run`

Rules built in
  * existing glossary entries only GAIN items (sense, commentary, synonyms, references, tags); no field is overwritten
  * new entries get status "imported", tag "kosha-import" and the page number in `source`
  * the full printed text of every entry is kept in work/kosha/<id>/entries_audit.jsonl, so nothing is lost
  * every Gemini answer is cached; re-running costs nothing;  --dry-run / --max-calls as in gemini_glossary.py
"""
from __future__ import annotations

import argparse
import base64
import collections
import hashlib
import json
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import gemini_glossary as gg

__version__ = "1.0.0"


# ----------------------------------------------------------------------------------------- profile + paths
def load_profile(path: str) -> Dict[str, Any]:
    prof = json.loads(Path(path).read_text(encoding="utf-8"))
    for k in ("id", "name"):
        if not prof.get(k):
            raise SystemExit(f"profile {path}: '{k}' is required")
    prof.setdefault("short_name", prof["name"])
    prof.setdefault("work_code", "")
    prof.setdefault("credit", "")
    prof.setdefault("layout", "")
    for k in ("language_abbreviations", "gram_abbreviations", "reference_abbreviations"):
        prof.setdefault(k, {})
    return prof


def kdir(a: argparse.Namespace, prof: Dict[str, Any]) -> Path:
    return Path(a.work) / "kosha" / prof["id"]


def leaf_no(p: Path) -> int:
    m = re.search(r"(\d+)", p.stem)
    return int(m.group(1)) if m else 0


def norm_label(s: Any) -> str:
    return re.sub(r"[\s.\-\u2013\u2014:]+", "", str(s or "")).strip()


# ----------------------------------------------------------------------------------------- download / pages
def cmd_download(a: argparse.Namespace) -> int:
    prof = load_profile(a.profile)
    url = a.url or prof.get("pdf_url")
    if not url:
        raise SystemExit("no pdf_url in the profile (pass --url)")
    out = Path(a.out or (kdir(a, prof) / "book.pdf"))
    if out.exists() and not a.force:
        print(f"already there: {out}   (use --force to download again)")
        return 0
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".part")
    req = urllib.request.Request(url, headers={"User-Agent": "koshalaya-gemini/1.0"})
    print(f"downloading {url}")
    with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = nxt = 0
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if done >= nxt:
                print(f"  {done // (1 << 20)} MB" + (f" of {total // (1 << 20)} MB" if total else ""))
                nxt += 25 << 20
    tmp.replace(out)
    print(f"saved {out}")
    return 0


def cmd_pages(a: argparse.Namespace) -> int:
    prof = load_profile(a.profile)
    exe = shutil.which("pdftoppm")
    if not exe:
        raise SystemExit("pdftoppm (poppler) was not found. Install poppler (Windows: github.com/oschwartz10612/poppler-windows "
                         "releases, then add its bin folder to PATH; Linux: apt install poppler-utils), or save the pages "
                         f"yourself as JPEGs named p0081.jpg, p0082.jpg ... in {kdir(a, prof) / 'img'}")
    pdf = a.pdf or str(kdir(a, prof) / "book.pdf")
    first = a.first or prof.get("pdf_first")
    last = a.last or prof.get("pdf_last")
    if not first or not last:
        raise SystemExit("give --first and --last (PDF page numbers; the IA viewer's 'x/683' number is the PDF page)")
    out = Path(a.out or (kdir(a, prof) / "img"))
    out.mkdir(parents=True, exist_ok=True)
    subprocess.run([exe, "-jpeg", "-r", str(a.dpi), "-f", str(first), "-l", str(last), pdf, str(out / "p")], check=True)
    n = 0
    for f in list(out.glob("p-*.jpg")):
        num = int(f.stem.split("-")[1])
        f.replace(out / f"p{num:04d}.jpg")
        n += 1
    print(f"{n} page image(s) in {out}")
    return 0


# ----------------------------------------------------------------------------------------- Gemini vision
class Vision(gg.Gemini):
    def ask_image(self, system: str, prompt: str, image: bytes, mime: str) -> Any:
        h = hashlib.sha1("\x00".join([self.model, system, prompt, hashlib.sha1(image).hexdigest()]).encode("utf-8")).hexdigest()
        cp = self.cache_dir / f"{h}.json"
        if cp.exists() and not self.force:
            try:
                obj = json.loads(cp.read_text(encoding="utf-8"))
                self.cached += 1
                return obj
            except ValueError:
                pass
        if self.max_calls and self.calls >= self.max_calls:
            raise gg.StopRun(f"--max-calls {self.max_calls} reached")
        text, finish = self._post_image(system, prompt, image, mime)
        try:
            obj = gg.parse_json_text(text)
        except ValueError:
            raise ValueError(f"Gemini did not return valid JSON (finishReason {finish}; if MAX_TOKENS try --no-raw); "
                             f"first 120 chars: {text[:120]!r}")
        cp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        return obj

    def _post_image(self, system: str, prompt: str, image: bytes, mime: str) -> Tuple[str, str]:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        body = json.dumps({
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [
                {"inlineData": {"mimeType": mime, "data": base64.b64encode(image).decode("ascii")}},
                {"text": prompt}]}],
            "generationConfig": {"temperature": 0.0, "responseMimeType": "application/json"},
        }, ensure_ascii=False).encode("utf-8")
        wait = self.min_gap - (time.time() - self._last)
        if wait > 0:
            time.sleep(wait)
        last_err = ""
        data: Dict[str, Any] = {}
        for attempt in range(6):
            req = urllib.request.Request(url, data=body, method="POST", headers={
                "Content-Type": "application/json", "x-goog-api-key": self.key})
            try:
                self._last = time.time()
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    data = json.loads(r.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as ex:
                msg = ex.read().decode("utf-8", "replace")[:300]
                last_err = f"HTTP {ex.code}: {msg}"
                if ex.code in (429, 500, 502, 503, 504) and attempt < 5:
                    time.sleep(min(90, 5 * 2 ** attempt))
                    continue
                raise gg.GeminiError(last_err)
            except (urllib.error.URLError, TimeoutError, OSError) as ex:
                last_err = f"network error: {ex}"
                if attempt < 5:
                    time.sleep(min(60, 3 * 2 ** attempt))
                    continue
                raise gg.GeminiError(last_err)
        else:
            raise gg.GeminiError(last_err or "no answer")
        self.calls += 1
        cands = data.get("candidates") or []
        if not cands:
            raise gg.GeminiError("no candidates: " + json.dumps(data.get("promptFeedback", {}))[:300])
        parts = (cands[0].get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        um = data.get("usageMetadata") or {}
        self.tok_in += int(um.get("promptTokenCount") or 0)
        self.tok_out += int(um.get("candidatesTokenCount") or 0)
        return text, str(cands[0].get("finishReason") or "")


PAGE_SYSTEM = (
    "You read scanned pages of a printed Sanskrit/Ayurveda kosha (dictionary) and transcribe them faithfully into JSON. "
    "You never invent text and never 'correct' a word into a different word; if a letter is unreadable write ? in its place "
    "and lower the confidence. You do not translate. Reply with JSON only.")


def page_prompt(prof: Dict[str, Any], with_raw: bool) -> str:
    ctx = {"book": prof["name"], "layout": prof.get("layout", ""),
           "language_abbreviations": prof.get("language_abbreviations", {}),
           "gram_abbreviations": list(prof.get("gram_abbreviations", {}).keys()),
           "reference_abbreviations": prof.get("reference_abbreviations", {})}
    raw_line = ('  "raw": the complete printed text of the entry exactly as you read it,\n' if with_raw else "")
    return (
        "Transcribe the dictionary entries on this page.\n\n"
        f"ABOUT THE BOOK:\n{json.dumps(ctx, ensure_ascii=False, indent=1)}\n\n"
        "OUTPUT: ONE JSON object {\"printed_page\": \"<page number(s) printed on the page, as printed, or ''>\", "
        "\"entries\": [ENTRY, ...]}.\n"
        "ENTRY = {\n"
        "  \"headword\": the bold word that starts the entry, in Devanagari, without the trailing danda or numbering,\n"
        "  \"gram\": grammatical abbreviation printed right after the headword (e.g. gender), as printed, or \"\",\n"
        "  \"refs\": [references into the base text, each as printed, e.g. \"सू. ६\" (abbreviation + chapter/verse numbers)],\n"
        "  \"explanation\": the Sanskrit explanation / quotation text of the entry, as printed, or \"\",\n"
        "  \"synonyms\": [Sanskrit synonyms that are listed as synonyms],\n"
        "  \"glosses\": [{\"label\": language label exactly as printed, \"lang\": best guess among mr, gu, hi, en, bn, ta, te, kn, ml, "
        "la or \"\" if unsure, \"words\": [the meanings]}]   (Latin botanical / zoological names in Latin script -> lang la; "
        "other Latin-script words -> lang en),\n"
        "  \"continued\": true if the entry starts at the top of the page as the continuation of an entry of the previous page "
        "(headword may then be \"\"), else false,\n"
        + raw_line +
        "  \"conf\": high | medium | low\n}\n"
        "Rules: entries in reading order (if the image shows two pages side by side, read the LEFT page first, columns top to "
        "bottom); ignore running headers, page numbers, footers and 'Digitized by' lines; one ENTRY per headword; if the page "
        "has no dictionary entries return {\"printed_page\": \"\", \"entries\": []}.")


def cmd_extract(a: argparse.Namespace) -> int:
    prof = load_profile(a.profile)
    env = gg.load_env(a.env_file)
    base = kdir(a, prof)
    imgdir = Path(a.images or (base / "img"))
    imgs = sorted([p for p in imgdir.glob("*") if p.suffix.lower() in (".jpg", ".jpeg", ".png")], key=leaf_no)
    imgs = [p for p in imgs if (not a.first or leaf_no(p) >= a.first) and (not a.last or leaf_no(p) <= a.last)]
    pages_dir = base / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)
    todo = [p for p in imgs if a.force or not (pages_dir / f"p{leaf_no(p):04d}.json").exists()]
    print(f"page images: {len(imgs)}   still to read: {len(todo)}   (folder {imgdir})")
    if not todo:
        return 0
    prompt = page_prompt(prof, not a.no_raw)
    if a.dry_run:
        print("\n--- prompt (dry run, nothing sent) ---\n" + prompt)
        return 0
    b = gg.make_client(a, env, base / "cache")
    client = Vision(b.key, b.model, 60.0 / b.min_gap, base / "cache", force=a.force, max_calls=a.max_calls)
    t0 = time.time()
    failed: List[int] = []
    try:
        for p in todo:
            n = leaf_no(p)
            mime = "image/png" if p.suffix.lower() == ".png" else "image/jpeg"
            try:
                ans = client.ask_image(PAGE_SYSTEM, prompt, p.read_bytes(), mime)
            except (gg.GeminiError, ValueError) as ex:
                print(f"  page {n}: FAILED - {ex}")
                failed.append(n)
                continue
            ents = ans.get("entries") if isinstance(ans, dict) else None
            if not isinstance(ents, list):
                print(f"  page {n}: answer has no 'entries' list")
                failed.append(n)
                continue
            (pages_dir / f"p{n:04d}.json").write_text(json.dumps({
                "leaf": n, "printed_page": str(ans.get("printed_page") or ""), "model": client.model,
                "entries": [e for e in ents if isinstance(e, dict)]}, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"  page {n}: {len(ents)} entries")
    except gg.StopRun as ex:
        print(f"stopped: {ex}")
    print(f"\n{client.summary()}   failed pages: {failed or 'none'}   {time.time() - t0:.0f}s")
    print("  next:  show --page N  (compare with the book), then build")
    return 0


def cmd_show(a: argparse.Namespace) -> int:
    prof = load_profile(a.profile)
    f = kdir(a, prof) / "pages" / f"p{a.page:04d}.json"
    if not f.exists():
        raise SystemExit(f"{f} not found - run extract for that page first")
    d = json.loads(f.read_text(encoding="utf-8"))
    print(f"leaf {d['leaf']}   printed page {d.get('printed_page') or '?'}   model {d.get('model')}\n")
    for e in d["entries"]:
        print(f"* {e.get('headword') or '(continued)'}   [{e.get('gram', '')}]  refs: {', '.join(e.get('refs') or [])}   conf {e.get('conf', '?')}"
              + ("   (continued)" if e.get("continued") else ""))
        if e.get("explanation"):
            print(f"    explanation: {e['explanation'][:200]}")
        for g in e.get("glosses") or []:
            print(f"    {g.get('label', '')} [{g.get('lang', '')}]: {'; '.join(g.get('words') or [])}")
        if e.get("raw"):
            print(f"    raw: {e['raw'][:240]}")
    return 0


# ----------------------------------------------------------------------------------------- build
def clean_headword(sg: Any, s: Any) -> Tuple[str, List[str]]:
    t = sg.nfc(str(s or "")).strip()
    t = re.sub(r"[\s|।॥,;:.\-\u2013\u2014\d\u0966-\u096F]+$", "", t)
    t = re.sub(r"^[\s|।॥\-\u2013\u2014]+", "", t)
    parts = [x.strip() for x in re.split(r"[,/]", t) if x.strip()]
    if not parts:
        return "", []
    return parts[0], parts[1:]


def cmd_build(a: argparse.Namespace) -> int:
    prof = load_profile(a.profile)
    sg, dv, kd = gg.load_kosh(a.koshalaya)
    lm = dv.load_lemma_map(a.glossary_root or str(kd / sg.DEFAULT_ROOT), None)
    base = kdir(a, prof)
    files = sorted((base / "pages").glob("p*.json"), key=leaf_no)
    if not files:
        raise SystemExit(f"no page files in {base / 'pages'} - run extract first")
    lang_map = {norm_label(k): v for k, v in prof["language_abbreviations"].items()}
    gram_map = {norm_label(k): v for k, v in prof["gram_abbreviations"].items()}
    src_name = prof["short_name"]
    merged: List[Dict[str, Any]] = []
    stats: collections.Counter = collections.Counter()
    for pf in files:
        d = json.loads(pf.read_text(encoding="utf-8"))
        page = d.get("printed_page") or f"leaf {d['leaf']}"
        for e in d.get("entries") or []:
            stats["entries_read"] += 1
            hw = str(e.get("headword") or "").strip()
            e = dict(e)
            e["_page"] = page
            e["_leaf"] = d["leaf"]
            if e.get("continued") and merged and (not hw or sg.nfc(hw) == merged[-1].get("headword")):
                m = merged[-1]
                m["explanation"] = (m.get("explanation", "") + " " + str(e.get("explanation") or "")).strip()
                for k in ("refs", "synonyms", "glosses"):
                    m[k] = (m.get(k) or []) + (e.get(k) or [])
                m["raw"] = (m.get("raw", "") + "\n" + str(e.get("raw") or "")).strip()
                m.setdefault("_pages", [m["_page"]]).append(page)
                stats["continuations_joined"] += 1
                continue
            e["_pages"] = [page]
            merged.append(e)
    groups: Dict[str, List[Dict[str, Any]]] = collections.OrderedDict()
    bad: List[Dict[str, Any]] = []
    for e in merged:
        hw, alts = clean_headword(sg, e.get("headword"))
        if not hw or not sg.has_deva(hw) or len(hw) > 40 or "?" in hw:
            bad.append({"leaf": e["_leaf"], "headword": e.get("headword"), "reason": "unusable headword"})
            continue
        e["headword"], e["_alts"] = hw, alts
        groups.setdefault(hw, []).append(e)
    patches: List[Dict[str, Any]] = []
    audit: List[Dict[str, Any]] = []
    unmapped: collections.Counter = collections.Counter()
    low: List[str] = []
    today = time.strftime("%Y-%m-%d")
    for hw, items in groups.items():
        eid = lm.get(hw, "")
        if (a.mode == "new" and eid) or (a.mode == "existing" and not eid):
            continue
        senses: List[Dict[str, Any]] = []
        vy: List[Dict[str, Any]] = []
        syns: List[Dict[str, Any]] = []
        refs: List[Any] = []
        trs: Dict[str, List[str]] = {}
        pos = linga = ""
        alts: List[str] = []
        for e in items:
            audit.append({k: e.get(k) for k in ("headword", "gram", "refs", "explanation", "synonyms", "glosses", "raw", "conf", "_pages")})
            page = ", ".join(dict.fromkeys(e["_pages"]))
            src = f"{src_name}, p. {page}"
            if str(e.get("conf") or "").lower() == "low":
                low.append(f"{hw} (p. {page})")
            alts += [x for x in e.get("_alts", []) if x not in alts]
            g = gram_map.get(norm_label(e.get("gram")))
            if g and not pos:
                pos, linga = g.get("pos", ""), g.get("linga", "")
            tr: Dict[str, List[str]] = {}
            for gl in e.get("glosses") or []:
                if not isinstance(gl, dict):
                    continue
                lang = str(gl.get("lang") or "").strip().lower() or lang_map.get(norm_label(gl.get("label")), "")
                words = gg.strlist(gl.get("words"), maxn=10, maxlen=120)
                if not words:
                    continue
                if lang not in gg.LANG_NAMES and lang not in ("la", "sa"):
                    unmapped[str(gl.get("label") or "?")] += 1
                    continue
                tr.setdefault(lang, [])
                tr[lang] += [w for w in words if w not in tr[lang]]
            if tr:
                senses.append({"domain": "ayurveda", "source": src, "translations": tr})
                for lg, ws in tr.items():
                    trs.setdefault(lg, [])
                    trs[lg] += [w for w in ws if w not in trs[lg]]
            ex = re.sub(r"\s+", " ", str(e.get("explanation") or "")).strip()
            if ex:
                vy.append({"text": ex[:3000], "author": prof.get("credit", ""), "source": src})
            for s in gg.strlist(e.get("synonyms"), maxn=20, maxlen=60):
                syns.append({"word": sg.nfc(s), "source": src, "citation": f"p. {page}"})
            for r in gg.strlist(e.get("refs"), maxn=20, maxlen=60):
                refs.append({"work": prof.get("work_code", ""), "citation": r, "role": "usage", "note": src})
        tag = prof["id"]
        merge: Dict[str, Any] = {}
        if senses:
            merge["senses"] = senses
        if vy:
            merge["vyakhya"] = vy
        if syns:
            merge["synonyms"] = syns
        if refs:
            merge["references"] = refs
        if not merge:
            stats["skipped_empty"] += 1
            continue
        merge["tags"] = ["kosha-import", tag]
        if eid:
            patches.append({"id": eid, "merge": merge})
            stats["existing_entries_enriched"] += 1
        else:
            merge.update({"status": "imported", "lemma_roman": sg.deva_to_iast(hw),
                          "notes": f"Imported {today} from {src_name} (page images read by Gemini {items[0].get('_model', '')}). "
                                   "Verify against the printed book."})
            if pos:
                merge["pos"] = pos
            if linga:
                merge["grammar"] = {"linga": linga}
            if alts:
                merge["alt_spellings"] = alts
            if trs:
                merge["translations"] = trs
            patches.append({"lemma": hw, "create_if_missing": True, "merge": merge})
            stats["new_entries"] += 1
    per = max(1, a.per_file)
    out_files = []
    for i in range(0, len(patches), per):
        p = Path(a.work) / f"patch_kosha_{prof['id']}_{i // per + 1:03d}.json"
        p.write_text(json.dumps({"patches": patches[i:i + per]}, ensure_ascii=False, indent=1), encoding="utf-8")
        out_files.append(p)
    with open(base / "entries_audit.jsonl", "w", encoding="utf-8", newline="\n") as fh:
        for r in audit:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    rep = {"pages": len(files), "stats": dict(stats), "headwords": len(groups), "bad_headwords": bad,
           "low_confidence": low, "unmapped_gloss_labels": dict(unmapped)}
    (base / "build_report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"pages: {len(files)}   entries read: {stats['entries_read']}   headwords: {len(groups)}   "
          f"new: {stats['new_entries']}   existing enriched: {stats['existing_entries_enriched']}")
    print(f"unusable headwords: {len(bad)}   low-confidence entries: {len(low)}   unmapped gloss labels: {dict(unmapped) or 'none'}")
    print(f"report: {base / 'build_report.json'}   audit (full printed text): {base / 'entries_audit.jsonl'}")
    for p in out_files[:3]:
        print(f"  next:  python sanskrit_glossary.py patch {p} --dry-run")
    if len(out_files) > 3:
        print(f"  ... and {len(out_files) - 3} more patch file(s)")
    print(f"  once:  python sanskrit_glossary.py source-set {prof['id']} --name \"{prof['name']}\" --status "
          f"{prof.get('source_status', 'verify')} --url {prof.get('url', '')}")
    return 0


# ----------------------------------------------------------------------------------------- CLI
def main(argv: Optional[List[str]] = None) -> int:
    for st in (sys.stdout, sys.stderr):
        try:
            st.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass
    p = argparse.ArgumentParser(prog="kosha_import", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp: argparse.ArgumentParser, ai: bool = False) -> None:
        sp.add_argument("--profile", required=True, help="profiles/<kosha>.json")
        sp.add_argument("--work", default="work")
        sp.add_argument("--koshalaya")
        sp.add_argument("--glossary-root")
        sp.add_argument("--env-file", default=".env")
        if ai:
            sp.add_argument("--model")
            sp.add_argument("--rpm", type=float, default=0)
            sp.add_argument("--max-calls", type=int, default=0)
            sp.add_argument("--force", action="store_true")
            sp.add_argument("--dry-run", action="store_true")

    d = sub.add_parser("download", help="download the PDF from archive.org")
    common(d)
    d.add_argument("--url")
    d.add_argument("--out")
    d.add_argument("--force", action="store_true")
    d.set_defaults(fn=cmd_download)

    g = sub.add_parser("pages", help="PDF pages -> JPEG images (needs pdftoppm)")
    common(g)
    g.add_argument("--pdf")
    g.add_argument("--first", type=int)
    g.add_argument("--last", type=int)
    g.add_argument("--dpi", type=int, default=150)
    g.add_argument("--out")
    g.set_defaults(fn=cmd_pages)

    e = sub.add_parser("extract", help="Gemini reads each page image -> work/kosha/<id>/pages/pNNNN.json")
    common(e, ai=True)
    e.add_argument("--images", help="folder of page images (default: work/kosha/<id>/img)")
    e.add_argument("--first", type=int)
    e.add_argument("--last", type=int)
    e.add_argument("--no-raw", action="store_true", help="do not ask for the raw text (shorter answers)")
    e.set_defaults(fn=cmd_extract)

    s = sub.add_parser("show", help="print what was read for one page")
    common(s)
    s.add_argument("--page", type=int, required=True, help="PDF page / leaf number")
    s.set_defaults(fn=cmd_show)

    b = sub.add_parser("build", help="pages -> glossary patch files")
    common(b)
    b.add_argument("--mode", choices=["both", "new", "existing"], default="both",
                   help="new = only headwords not in the glossary; existing = only enrich existing entries")
    b.add_argument("--per-file", type=int, default=300)
    b.set_defaults(fn=cmd_build)

    a = p.parse_args(argv)
    env = gg.load_env(a.env_file)
    if hasattr(a, "koshalaya") and not a.koshalaya:
        import os
        a.koshalaya = os.environ.get("KOSHALAYA_DIR") or env.get("KOSHALAYA_DIR") or "."
    try:
        return int(a.fn(a) or 0)
    except KeyboardInterrupt:
        print("\ninterrupted - pages already read are saved; run the same command again to continue", file=sys.stderr)
        return 130
    except (OSError, ValueError, gg.GeminiError, subprocess.CalledProcessError) as ex:
        print(f"error: {ex}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
