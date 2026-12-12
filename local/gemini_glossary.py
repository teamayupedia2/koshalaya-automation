#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gemini_glossary.py  --  let Gemini fill the gaps between Samhitalaya verses and the Koshalaya glossary
(single file, standard library only).

It sits NEXT TO your existing sanskrit_glossary.py and dcs_verse_words.py (it imports them, never edits them).

What it does
  unlinked        which words of your chapterWords files still have NO glossary entry?  (counts, contexts)
  enrich          ask Gemini to write DRAFT glossary entries for those lemmas  -> patch files for
                  `python sanskrit_glossary.py patch FILE --dry-run`
  lemmatize       texts that DCS does not cover: ask Gemini to split every verse into words with lemma,
                  vibhakti, vachana, linga ...  -> chapterWords NDJSON (same format as dcs_verse_words.py)
  relink          after new glossary entries exist: fill the empty entryId of an existing NDJSON (no AI)
  structure-gram  turn the DCS text "Nom Sing Masc" into vibhakti / vachana / linga fields (no AI)

Safety rules built in
  * every AI entry is status "draft", tagged "ai-draft", with the model name in `source` and `notes`
  * existing glossary entries are never touched (lemmas that already exist are skipped)
  * a verse is accepted only if the words Gemini returns reproduce the verse text (--min-match)
  * every answer is cached in ./work/cache, so a re-run (or a crash) costs nothing
  * --dry-run shows the prompt and the number of calls without calling Gemini; --max-calls caps a run

Setup: copy .env.example to .env and fill GEMINI_API_KEY and GEMINI_MODEL.   See README.md.
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import difflib
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

__version__ = "1.0.0"

LANG_NAMES = {"en": "English", "hi": "Hindi", "mr": "Marathi", "gu": "Gujarati", "ta": "Tamil", "te": "Telugu",
              "kn": "Kannada", "ml": "Malayalam", "bn": "Bengali", "pa": "Punjabi", "or": "Odia", "ne": "Nepali"}
POS_ALLOWED = ["noun", "pronoun", "adjective", "numeral", "verb", "participle", "indeclinable", "upasarga",
               "nipata", "dhatu", "compound", "prefix", "suffix", "other"]
LINGA_ALLOWED = ["masculine", "feminine", "neuter", "any"]
UPOS = {"NOUN", "PROPN", "VERB", "AUX", "ADJ", "ADV", "PRON", "NUM", "PART", "ADP", "CCONJ", "SCONJ", "INTJ", "DET", "X"}
CASE_ABBR = {1: "Nom", 2: "Acc", 3: "Ins", 4: "Dat", 5: "Abl", 6: "Gen", 7: "Loc", 8: "Voc"}
NUM_ABBR = {"eka": "Sing", "dvi": "Dual", "bahu": "Plur"}
GEN_ABBR = {"masculine": "Masc", "feminine": "Fem", "neuter": "Neut"}
CASE_FROM = {v: k for k, v in CASE_ABBR.items()}
NUM_FROM = {v: k for k, v in NUM_ABBR.items()}
GEN_FROM = {v: k for k, v in GEN_ABBR.items()}
TENSE_MOOD = {"Pres", "Past", "Fut", "Aor", "Perf", "Impf", "Pqp", "Imp", "Opt", "Ind", "Sub", "Cond", "Ben", "Prec"}


class GeminiError(Exception):
    pass


class StopRun(Exception):
    pass


# ----------------------------------------------------------------------------------------- small helpers
def load_env(path: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    p = Path(path)
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def load_kosh(folder: Optional[str]):
    d = Path(folder or ".").resolve()
    if not (d / "sanskrit_glossary.py").exists():
        raise SystemExit(f"sanskrit_glossary.py not found in {d}.\n"
                         "Run this from your koshalaya folder, or pass --koshalaya DIR, or set KOSHALAYA_DIR in .env.")
    sys.path.insert(0, str(d))
    import sanskrit_glossary as sg  # type: ignore
    import dcs_verse_words as dv  # type: ignore
    return sg, dv, d


def read_ndjson(path: str) -> Iterable[Dict[str, Any]]:
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                yield json.loads(line)


def write_ndjson(path: Path, docs: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        for d in docs:
            fh.write(json.dumps(d, ensure_ascii=False) + "\n")


def strlist(v: Any, maxn: int = 6, maxlen: int = 90) -> List[str]:
    if isinstance(v, str):
        v = [v]
    out: List[str] = []
    if isinstance(v, list):
        for x in v:
            s = re.sub(r"\s+", " ", str(x)).strip()
            if s and s not in out and len(s) <= maxlen:
                out.append(s)
    return out[:maxn]


def parse_json_text(text: str) -> Any:
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    try:
        return json.loads(t)
    except ValueError:
        i, j = t.find("{"), t.rfind("}")
        if i >= 0 and j > i:
            return json.loads(t[i:j + 1])
        raise


# ----------------------------------------------------------------------------------------- Gemini (REST)
class Gemini:
    def __init__(self, key: str, model: str, rpm: float, cache_dir: Path, force: bool = False,
                 max_calls: int = 0, timeout: int = 240) -> None:
        self.key, self.model, self.force = key, model, force
        self.max_calls, self.timeout = max_calls, timeout
        self.min_gap = 60.0 / max(0.1, rpm)
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.calls = self.cached = self.tok_in = self.tok_out = 0
        self._last = 0.0

    def ask(self, system: str, prompt: str) -> Any:
        h = hashlib.sha1("\x00".join([self.model, system, prompt]).encode("utf-8")).hexdigest()
        cp = self.cache_dir / f"{h}.json"
        if cp.exists() and not self.force:
            try:
                obj = json.loads(cp.read_text(encoding="utf-8"))
                self.cached += 1
                return obj
            except ValueError:
                pass
        if self.max_calls and self.calls >= self.max_calls:
            raise StopRun(f"--max-calls {self.max_calls} reached")
        text, finish = self._post(system, prompt)
        try:
            obj = parse_json_text(text)
        except ValueError:
            raise ValueError(f"Gemini did not return valid JSON (finishReason {finish}); first 120 chars: {text[:120]!r}")
        cp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        return obj

    def _post(self, system: str, prompt: str) -> Tuple[str, str]:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        body = json.dumps({
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"},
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
                raise GeminiError(last_err)
            except (urllib.error.URLError, TimeoutError, OSError) as ex:
                last_err = f"network error: {ex}"
                if attempt < 5:
                    time.sleep(min(60, 3 * 2 ** attempt))
                    continue
                raise GeminiError(last_err)
        else:
            raise GeminiError(last_err or "no answer")
        self.calls += 1
        cands = data.get("candidates") or []
        if not cands:
            raise GeminiError("no candidates: " + json.dumps(data.get("promptFeedback", {}))[:300])
        parts = (cands[0].get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        um = data.get("usageMetadata") or {}
        self.tok_in += int(um.get("promptTokenCount") or 0)
        self.tok_out += int(um.get("candidatesTokenCount") or 0)
        return text, str(cands[0].get("finishReason") or "")

    def summary(self) -> str:
        return (f"Gemini calls: {self.calls} new, {self.cached} from cache   tokens in/out: "
                f"{self.tok_in}/{self.tok_out}   model: {self.model}")


def make_client(a: argparse.Namespace, env: Dict[str, str], cache_dir: Path) -> Gemini:
    key = os.environ.get("GEMINI_API_KEY") or env.get("GEMINI_API_KEY", "")
    model = a.model or os.environ.get("GEMINI_MODEL") or env.get("GEMINI_MODEL", "")
    if not key:
        raise SystemExit("GEMINI_API_KEY is missing (put it in .env - see .env.example).")
    if not model:
        raise SystemExit("GEMINI_MODEL is missing. Pick a model name from https://ai.google.dev/gemini-api/docs/models "
                         "and put it in .env (or pass --model).")
    rpm = a.rpm or float(env.get("GEMINI_RPM") or 10)
    return Gemini(key, model, rpm, cache_dir, force=a.force, max_calls=a.max_calls)


# ----------------------------------------------------------------------------------------- command: unlinked
def cmd_unlinked(a: argparse.Namespace) -> int:
    sg, dv, kd = load_kosh(a.koshalaya)
    existing: set = set()
    if not a.no_glossary:
        existing = set(dv.load_lemma_map(a.glossary_root or str(kd / sg.DEFAULT_ROOT), None))
    total = linked = 0
    info: Dict[str, Dict[str, Any]] = {}
    for path in a.ndjson:
        for doc in read_ndjson(path):
            code = str(doc.get("samhitaCode") or "")
            for v in doc.get("verses") or []:
                words = v.get("words") or []
                forms = [str(w.get("form") or "") for w in words]
                for i, w in enumerate(words):
                    if w.get("pos") in ("PUNCT", "SYM"):
                        continue
                    total += 1
                    lem = sg.nfc(str(w.get("lemma") or "")).strip()
                    if w.get("entryId") or lem in existing:
                        linked += 1
                        continue
                    if not lem:
                        continue
                    r = info.setdefault(lem, {"lemma": lem, "count": 0, "pos": collections.Counter(),
                                              "codes": collections.Counter(), "contexts": []})
                    r["count"] += 1
                    r["pos"][str(w.get("pos") or "")] += 1
                    r["codes"][code] += 1
                    if len(r["contexts"]) < 3 and all(c["shlokaId"] != v.get("shlokaId") for c in r["contexts"]):
                        r["contexts"].append({"shlokaId": v.get("shlokaId"),
                                              "text": " ".join(forms[max(0, i - 5): i + 6])})
    rows = sorted(info.values(), key=lambda r: -r["count"])
    for r in rows:
        r["pos"] = r["pos"].most_common(1)[0][0] if r["pos"] else ""
        r["codes"] = [c for c, _ in r["codes"].most_common(4) if c]
    unlinked_words = sum(r["count"] for r in rows)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"generated": dt.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
                               "words": total, "linked": linked, "unlinkedWords": unlinked_words,
                               "lemmas": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"words: {total}   linked: {linked} ({(100.0 * linked / total) if total else 0:.1f}%)   "
          f"unlinked occurrences: {unlinked_words}   distinct unlinked lemmas: {len(rows)}")
    acc = 0
    marks = {50, 200, 1000, 5000, 20000}
    for n, r in enumerate(rows, 1):
        acc += r["count"]
        if n in marks and unlinked_words:
            print(f"  top {n:>6} lemmas cover {100.0 * acc / unlinked_words:5.1f}% of the unlinked occurrences")
    print(f"wrote {out}")
    return 0


# ----------------------------------------------------------------------------------------- command: enrich
ENRICH_SYSTEM = (
    "You are a careful Sanskrit lexicographer helping an Ayurveda glossary. You STRUCTURE what is known; you never invent. "
    "If you are not sure of a field, leave it empty ('' or []) and lower the confidence. Prefer the sense used in Ayurvedic "
    "and Sanskrit scientific texts (Caraka, Susruta, Vagbhata, Amarakosha) and give that sense first. Reply with JSON only.")


def enrich_prompt(items: List[Dict[str, Any]], langs: List[str], dictmap: Dict[str, str]) -> str:
    payload = []
    for it in items:
        d: Dict[str, Any] = {"lemma": it["lemma"], "pos_hint": it.get("pos") or "", "seen_in_texts": it.get("codes") or [],
                             "examples_words_of_verse": [c["text"] for c in it.get("contexts", [])][:3]}
        ref = dictmap.get(it["lemma"])
        if ref:
            d["reference_text"] = str(ref)[:1500]
        payload.append(d)
    names = ", ".join(f"{k} = {LANG_NAMES.get(k, k)}" for k in langs)
    return (
        "Write one glossary entry for each lemma below.\n\n"
        f"INPUT:\n{json.dumps(payload, ensure_ascii=False, indent=1)}\n\n"
        "OUTPUT: ONE JSON object {\"entries\": [ENTRY, ...]} with exactly one ENTRY per input lemma, in the same order; "
        "`lemma` copied letter for letter. ENTRY has these keys:\n"
        "  lemma, pos (one of: " + ", ".join(POS_ALLOWED) + "),\n"
        "  linga (masculine|feminine|neuter|any, or '' when not a noun/adjective), anta (e.g. akaranta, or ''),\n"
        "  dhatu: [{root (Devanagari), gana ('1'-'10' or ''), pada (parasmaipada|atmanepada|ubhayapada|''), pratyaya, artha}],\n"
        "  vyutpatti: one short Sanskrit derivation line or '',\n"
        "  senses: [{artha (short Sanskrit gloss), domain (ayurveda|general|grammar|philosophy|...), "
        "translations: {lang: [meanings]}}],\n"
        "  translations: {lang: [meanings]}   (entry-level meaning),\n"
        "  ayurveda_note: one line or '', confidence: high|medium|low.\n"
        f"Translation languages: {names}. 1-4 short meanings per language; use [] for a language you cannot do reliably.\n"
        "Rules: use `reference_text` when given and do not contradict it; the examples are only the words of a verse "
        "(unsandhied) to show the usage; give at most 4 senses; for verb roots put the root in dhatu and pos 'dhatu' or 'verb'; "
        "proper names -> pos 'noun' and say it is a name in the first sense.")


def clean_entry(sg: Any, raw: Any, lemma: str, langs: List[str], model: str, today: str) -> Tuple[Optional[Dict[str, Any]], str]:
    if not isinstance(raw, dict):
        return None, "answer is not an object"
    if sg.nfc(str(raw.get("lemma") or "")).strip() != lemma:
        return None, "lemma changed or missing"
    src = f"Gemini ({model}) - AI draft, unverified"
    pos = str(raw.get("pos") or "").strip().lower()
    if pos not in POS_ALLOWED:
        pos = "other"
    linga = str(raw.get("linga") or "").strip().lower()
    if linga not in LINGA_ALLOWED:
        linga = ""

    def trs(d: Any) -> Dict[str, List[str]]:
        out: Dict[str, List[str]] = {}
        if isinstance(d, dict):
            for lg in langs:
                vals = strlist(d.get(lg))
                if vals:
                    out[lg] = vals
        return out

    senses = []
    for s in (raw.get("senses") or [])[:4]:
        if not isinstance(s, dict):
            continue
        artha = re.sub(r"\s+", " ", str(s.get("artha") or "")).strip()[:160]
        tr = trs(s.get("translations"))
        if artha or tr:
            row: Dict[str, Any] = {"source": src}
            if artha:
                row["artha"] = artha
            dom = re.sub(r"[^a-z_\- ]", "", str(s.get("domain") or "").lower())[:30].strip()
            if dom:
                row["domain"] = dom
            if tr:
                row["translations"] = tr
            senses.append(row)
    entry_tr = trs(raw.get("translations"))
    if not senses and not entry_tr:
        return None, "no meaning given"
    dhatu = []
    for d in (raw.get("dhatu") or [])[:3]:
        if isinstance(d, dict) and str(d.get("root") or "").strip():
            dhatu.append({"root": sg.nfc(str(d["root"])).strip(), "gana": str(d.get("gana") or "").strip()[:3],
                          "pada": str(d.get("pada") or "").strip()[:20], "pratyaya": str(d.get("pratyaya") or "").strip()[:40],
                          "artha": str(d.get("artha") or "").strip()[:160], "source": src})
    conf = str(raw.get("confidence") or "low").strip().lower()
    if conf not in ("high", "medium", "low"):
        conf = "low"
    note = f"AI draft ({model}, {today}); confidence {conf}. Unreviewed - verify against pramana before publishing."
    ay = re.sub(r"\s+", " ", str(raw.get("ayurveda_note") or "")).strip()[:300]
    if ay:
        note += " Ayurveda note: " + ay
    merge: Dict[str, Any] = {"pos": pos, "status": "draft", "lemma_roman": sg.deva_to_iast(lemma),
                             "tags": ["ai-draft", "gemini"] + (["ai-low-confidence"] if conf == "low" else []),
                             "notes": note}
    gr = {k: v for k, v in (("linga", linga), ("anta", str(raw.get("anta") or "").strip()[:30])) if v}
    if gr:
        merge["grammar"] = gr
    if dhatu:
        merge["mula_dhatu"] = dhatu
    vy = re.sub(r"\s+", " ", str(raw.get("vyutpatti") or "")).strip()[:300]
    if vy:
        merge["vyutpatti"] = [{"text": vy, "source": src}]
    if senses:
        merge["senses"] = senses
    if entry_tr:
        merge["translations"] = entry_tr
    return merge, conf


def cmd_enrich(a: argparse.Namespace) -> int:
    sg, dv, kd = load_kosh(a.koshalaya)
    env = load_env(a.env_file)
    work = Path(a.work)
    work.mkdir(parents=True, exist_ok=True)
    data = json.loads(Path(a.unlinked).read_text(encoding="utf-8"))
    lm = dv.load_lemma_map(a.glossary_root or str(kd / sg.DEFAULT_ROOT), None)
    langs = [x.strip() for x in a.langs.split(",") if x.strip()]
    dictmap = json.loads(Path(a.dict).read_text(encoding="utf-8")) if a.dict else {}
    todo = [it for it in data["lemmas"] if it["count"] >= a.min_count and sg.nfc(it["lemma"]) not in lm]
    todo = todo[a.offset:(a.offset + a.limit) if a.limit else None]
    batches = [todo[i:i + a.batch] for i in range(0, len(todo), a.batch)]
    print(f"lemmas to write: {len(todo)}   Gemini calls needed: {len(batches)}   (already in glossary are skipped)")
    if not batches:
        return 0
    if a.dry_run:
        print("\n--- first prompt (dry run, nothing sent) ---\n" + enrich_prompt(batches[0], langs, dictmap))
        return 0
    client = make_client(a, env, work / "cache" / "enrich")
    run = a.run_id or time.strftime("%Y%m%d-%H%M%S")
    today = time.strftime("%Y-%m-%d")
    patches: List[Dict[str, Any]] = []
    rejects: List[Dict[str, Any]] = []
    t0 = time.time()
    try:
        for n, b in enumerate(batches, 1):
            try:
                ans = client.ask(ENRICH_SYSTEM, enrich_prompt(b, langs, dictmap))
            except (GeminiError, ValueError) as ex:
                print(f"  batch {n}/{len(batches)} FAILED: {ex}")
                rejects += [{"lemma": it["lemma"], "reason": f"batch failed: {ex}"} for it in b]
                continue
            ents = ans.get("entries") if isinstance(ans, dict) else ans
            by_lemma = {sg.nfc(str(e.get("lemma") or "")).strip(): e for e in (ents or []) if isinstance(e, dict)}
            ok = 0
            for it in b:
                lemma = sg.nfc(it["lemma"])
                merge, why = clean_entry(sg, by_lemma.get(lemma), lemma, langs, client.model, today)
                if merge is None:
                    rejects.append({"lemma": lemma, "reason": why})
                    continue
                patches.append({"lemma": lemma, "create_if_missing": True, "merge": merge})
                ok += 1
            print(f"  batch {n}/{len(batches)}: {ok}/{len(b)} entries ok")
    except StopRun as ex:
        print(f"stopped: {ex}")
    per = max(1, a.per_file)
    files = []
    for i in range(0, len(patches), per):
        p = work / f"patch_enrich_{run}_{i // per + 1:03d}.json"
        p.write_text(json.dumps({"patches": patches[i:i + per]}, ensure_ascii=False, indent=1), encoding="utf-8")
        files.append(p)
    (work / f"enrich_{run}.report.json").write_text(json.dumps({
        "run": run, "model": client.model, "written": len(patches), "rejected": rejects}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    (work / f"enrich_{run}.lemmas.txt").write_text("\n".join(p["lemma"] for p in patches), encoding="utf-8")
    print(f"\n{len(patches)} draft entries in {len(files)} patch file(s), {len(rejects)} rejected "
          f"(see work/enrich_{run}.report.json)   {client.summary()}   {time.time() - t0:.0f}s")
    for p in files[:3]:
        print(f"  next:  python sanskrit_glossary.py patch {p} --dry-run")
    if len(files) > 3:
        print(f"  ... and {len(files) - 3} more file(s)")
    print("  then:  python sanskrit_glossary.py to-sanity   /   push-sanity   (and `relink` to fill the entryIds)")
    return 0


# ----------------------------------------------------------------------------------------- command: lemmatize
LEM_SYSTEM = (
    "You are a careful Sanskrit grammarian (Paninian tradition) analysing verses of Ayurveda texts word by word. "
    "You only list words that are really in the verse; you never add or drop words. If unsure of a grammatical value, "
    "leave it empty and set conf to low. Reply with JSON only.")


def lemmatize_prompt(verses: List[Dict[str, str]]) -> str:
    return (
        "Analyse each verse word by word.\n\n"
        f"INPUT:\n{json.dumps(verses, ensure_ascii=False, indent=1)}\n\n"
        "OUTPUT: ONE JSON object {\"verses\": [{\"id\": <same id>, \"words\": [WORD, ...]}]}, one item per input verse.\n"
        "WORD = {\"form\": the word UNSANDHIED, in Devanagari (undo sandhi),\n"
        "        \"lemma\": the dictionary form in Devanagari, same convention as the Digital Corpus of Sanskrit - nouns and "
        "adjectives: the stem (देव, not देवः); verb forms and participles: the root (भू, ज्ञा); indeclinables: the word itself,\n"
        "        \"pos\": one of NOUN, PROPN, VERB, AUX, ADJ, ADV, PRON, NUM, PART, ADP, CCONJ, SCONJ, INTJ, DET, X,\n"
        "        \"case\": 1-8 (vibhakti) for declined words, \"Cpd\" for a NON-final member of a compound, \"\" otherwise,\n"
        "        \"number\": eka | dvi | bahu | \"\",  \"gender\": masculine | feminine | neuter | \"\",\n"
        "        \"person\": 1 | 2 | 3 | \"\" (finite verbs),  \"lakara\": lat | lit | lut | lrt | lot | lan | vidhiling | "
        "ashirling | lun | lrn | \"\" (finite verbs),\n"
        "        \"conf\": high | medium | low}\n"
        "Rules: list EVERY word of the verse in order; split compounds into their members (each member is its own WORD); "
        "do not output danda, punctuation or verse numbers; `padaccheda_hint`, when given, may help but can be wrong.")


def gram_label(w: Dict[str, Any]) -> str:
    parts: List[str] = []
    case = w.get("case")
    if isinstance(case, int) and case in CASE_ABBR:
        parts.append(CASE_ABBR[case])
    elif case == "Cpd":
        parts.append("Cpd")
    if w.get("vachana") in NUM_ABBR:
        parts.append(NUM_ABBR[w["vachana"]])
    if w.get("linga") in GEN_ABBR:
        parts.append(GEN_ABBR[w["linga"]])
    if w.get("purusha"):
        parts.append(str(w["purusha"]))
    if w.get("lakara"):
        parts.append(str(w["lakara"]))
    return " ".join(parts)


def word_row(sg: Any, raw: Any, lemma_map: Dict[str, str]) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    form = sg.nfc(str(raw.get("form") or "")).strip()
    lemma = sg.nfc(str(raw.get("lemma") or "")).strip()
    if not form or not lemma or not sg.has_deva(form):
        return None
    pos = str(raw.get("pos") or "").strip().upper()
    if pos not in UPOS:
        pos = "X"
    row: Dict[str, Any] = {"form": form, "lemma": lemma, "entryId": lemma_map.get(lemma, ""), "pos": pos}
    case = raw.get("case")
    try:
        if str(case).strip() in ("1", "2", "3", "4", "5", "6", "7", "8"):
            row["vibhakti"] = int(str(case).strip())
    except ValueError:
        pass
    num = str(raw.get("number") or "").strip().lower()
    if num in NUM_ABBR:
        row["vachana"] = num
    gen = str(raw.get("gender") or "").strip().lower()
    if gen in GEN_ABBR:
        row["linga"] = gen
    per = str(raw.get("person") or "").strip()
    if per in ("1", "2", "3"):
        row["purusha"] = per
    lak = re.sub(r"[^a-z]", "", str(raw.get("lakara") or "").lower())[:12]
    if lak:
        row["lakara"] = lak
    g = gram_label({"case": row.get("vibhakti", "Cpd" if str(case).strip() == "Cpd" else ""), **row})
    if g:
        row["gram"] = g
    conf = str(raw.get("conf") or "").strip().lower()
    if conf in ("high", "medium", "low"):
        row["conf"] = conf
    row["auto"] = True
    return row


def cmd_lemmatize(a: argparse.Namespace) -> int:
    sg, dv, kd = load_kosh(a.koshalaya)
    env = load_env(a.env_file)
    work = Path(a.work)
    work.mkdir(parents=True, exist_ok=True)
    lemma_map = dv.load_lemma_map(a.glossary_root or str(kd / sg.DEFAULT_ROOT), None)
    skip: set = set()
    for p in a.skip_ndjson or []:
        for d in read_ndjson(p):
            if d.get("chapterKey"):
                skip.add(d["chapterKey"])
    wanted = {x.strip() for x in a.chapters.split(",") if x.strip()} if a.chapters else None
    chapters = []
    for ch in sg.iter_sanity_chapters(a.samhitalaya, False, [a.code]):
        key = dv.chapter_key(ch)
        if not key or (wanted and key not in wanted):
            continue
        if key in skip and not a.include_existing:
            continue
        chapters.append((key, ch))
    chapters.sort(key=lambda kc: (int(kc[1].get("sthana") or 0), int(kc[1].get("chapter") or 0)))
    if a.limit_chapters:
        chapters = chapters[:a.limit_chapters]
    total_verses = sum(len(ch.get("verses") or []) for _, ch in chapters)
    calls = sum((len([v for v in (ch.get("verses") or []) if v.get("shlokaId") and v.get("mula")]) + a.batch_verses - 1)
                // a.batch_verses for _, ch in chapters)
    print(f"chapters: {len(chapters)} (skipped because DCS already built them: {len(skip)})   verses: {total_verses}   "
          f"Gemini calls needed: ~{calls}")
    if not chapters:
        return 0

    def verse_items(ch: Dict[str, Any]) -> List[Dict[str, str]]:
        items = []
        for v in ch.get("verses") or []:
            sid, mula = str(v.get("shlokaId") or "").strip(), str(v.get("mula") or "").strip()
            if not sid or not mula or v.get("isColophon"):
                continue
            it = {"id": sid, "mula": mula}
            pc = str(v.get("sandhiviccheda") or "").strip()
            if pc:
                it["padaccheda_hint"] = pc
            items.append(it)
        return items

    if a.dry_run:
        first = verse_items(chapters[0][1])[:a.batch_verses]
        print("\n--- first prompt (dry run, nothing sent) ---\n" + lemmatize_prompt(first))
        return 0
    client = make_client(a, env, work / "cache" / "lemmatize")
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    docs: List[Dict[str, Any]] = []
    report: List[Dict[str, Any]] = []
    t0 = time.time()
    try:
        for key, ch in chapters:
            items = verse_items(ch)
            sk_by_id = {it["id"]: dv.skeleton_deva(it["mula"]) for it in items}
            done: Dict[str, List[Dict[str, Any]]] = {}
            bad: List[Dict[str, Any]] = []
            for i in range(0, len(items), a.batch_verses):
                chunk = items[i:i + a.batch_verses]
                try:
                    ans = client.ask(LEM_SYSTEM, lemmatize_prompt(chunk))
                except (GeminiError, ValueError) as ex:
                    bad += [{"shlokaId": it["id"], "reason": f"call failed: {ex}"} for it in chunk]
                    continue
                got = {str(v.get("id")): v for v in (ans.get("verses") if isinstance(ans, dict) else ans) or []
                       if isinstance(v, dict)}
                for it in chunk:
                    rows = [r for r in (word_row(sg, w, lemma_map) for w in (got.get(it["id"], {}).get("words") or [])) if r]
                    if not rows:
                        bad.append({"shlokaId": it["id"], "reason": "no words returned"})
                        continue
                    joined = dv.skeleton_deva("".join(r["form"] for r in rows))
                    ratio = difflib.SequenceMatcher(None, sk_by_id[it["id"]], joined, autojunk=False).ratio()
                    if ratio < a.min_match:
                        bad.append({"shlokaId": it["id"], "reason": f"words do not match the verse (ratio {ratio:.2f})"})
                        continue
                    done[it["id"]] = rows
            vs = []
            for j, it in enumerate(items):
                if it["id"] in done:
                    ws = [{"_key": f"w{k}", "_type": "wordRef", **r} for k, r in enumerate(done[it["id"]])]
                    vs.append({"_key": f"v{j}", "_type": "verseWords", "shlokaId": it["id"], "words": ws})
            linked = sum(1 for v in vs for w in v["words"] if w.get("entryId"))
            nwords = sum(len(v["words"]) for v in vs)
            doc: Dict[str, Any] = {
                "_id": f"cw-{key}", "_type": "chapterWords", "title": f"{key} · words",
                "chapterKey": key, "samhitaCode": a.code, "source": f"Gemini ({client.model}) - AI draft, unreviewed",
                "sourceFile": "gemini", "coverage": round(len(vs) / len(items), 3) if items else 0.0,
                "verseCount": len(vs), "wordCount": nwords, "generatedAt": now, "verses": vs}
            if ch.get("sthana") not in (None, ""):
                doc["sthana"] = ch["sthana"]
            if ch.get("chapter") not in (None, ""):
                doc["chapter"] = ch["chapter"]
            if vs:
                docs.append(doc)
            report.append({"chapterKey": key, "verses": len(items), "accepted": len(vs), "words": nwords,
                           "linkedWords": linked, "rejected": bad})
            print(f"  {key}: {len(vs)}/{len(items)} verses accepted, {nwords} words, {linked} linked to the glossary")
    except StopRun as ex:
        print(f"stopped: {ex}")
    out = Path(a.out or str(work / f"chapterwords_{a.code}_gemini.ndjson"))
    big = [d["_id"] for d in docs if len(json.dumps(d, ensure_ascii=False).encode("utf-8")) > 3_000_000]
    if big:
        print(f"  ! {len(big)} documents exceed 3 MB (Sanity limit is 4 MB): {big[:5]}")
    write_ndjson(out, docs)
    rpt = out.with_suffix(".report.json")
    rpt.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\nwrote {out} ({len(docs)} documents) and {rpt}\n{client.summary()}   {time.time() - t0:.0f}s")
    print(f"  next:  python sanskrit_glossary.py push-sanity --ndjson {out} --dry-run")
    return 0


# ----------------------------------------------------------------------------------------- command: relink
def cmd_relink(a: argparse.Namespace) -> int:
    sg, dv, kd = load_kosh(a.koshalaya)
    lm = dv.load_lemma_map(a.glossary_root or str(kd / sg.DEFAULT_ROOT), None)
    docs, new, still, tot = [], 0, 0, 0
    for d in read_ndjson(a.ndjson):
        for v in d.get("verses") or []:
            for w in v.get("words") or []:
                tot += 1
                if not w.get("entryId"):
                    eid = lm.get(sg.nfc(str(w.get("lemma") or "")).strip(), "")
                    if eid:
                        w["entryId"] = eid
                        new += 1
                    else:
                        still += 1
        docs.append(d)
    out = Path(a.out or a.ndjson)
    write_ndjson(out, docs)
    print(f"words: {tot}   newly linked: {new}   still without an entry: {still}   wrote {out}")
    return 0


# ----------------------------------------------------------------------------------------- command: structure-gram
def cmd_structure_gram(a: argparse.Namespace) -> int:
    docs, n = [], 0
    for d in read_ndjson(a.ndjson):
        for v in d.get("verses") or []:
            for w in v.get("words") or []:
                g = str(w.get("gram") or "")
                if not g:
                    continue
                tm = []
                for tok in g.split():
                    if tok in CASE_FROM and "vibhakti" not in w:
                        w["vibhakti"] = CASE_FROM[tok]
                    elif tok in NUM_FROM and "vachana" not in w:
                        w["vachana"] = NUM_FROM[tok]
                    elif tok in GEN_FROM and "linga" not in w:
                        w["linga"] = GEN_FROM[tok]
                    elif tok in ("1", "2", "3") and "purusha" not in w:
                        w["purusha"] = tok
                    elif tok in TENSE_MOOD:
                        tm.append(tok.lower())
                if tm and "lakara" not in w:
                    w["lakara"] = "-".join(tm)
                n += 1
        docs.append(d)
    out = Path(a.out or a.ndjson)
    write_ndjson(out, docs)
    print(f"structured {n} words -> {out}   (run patch_glossary_ts.py once so Studio knows the new fields)")
    return 0


# ----------------------------------------------------------------------------------------- CLI
def main(argv: Optional[List[str]] = None) -> int:
    for st in (sys.stdout, sys.stderr):
        try:
            st.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass
    p = argparse.ArgumentParser(prog="gemini_glossary", description=__doc__.split("\n\n")[0])
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp: argparse.ArgumentParser, ai: bool = False) -> None:
        sp.add_argument("--koshalaya", help="folder with sanskrit_glossary.py (default: KOSHALAYA_DIR in .env, else here)")
        sp.add_argument("--glossary-root", help="glossary data folder (default: <koshalaya>/sanskrit_glossary)")
        sp.add_argument("--env-file", default=".env")
        if ai:
            sp.add_argument("--model", help="Gemini model name (default: GEMINI_MODEL in .env)")
            sp.add_argument("--rpm", type=float, default=0, help="requests per minute (default: GEMINI_RPM or 10)")
            sp.add_argument("--max-calls", type=int, default=0, help="stop after N new Gemini calls (0 = no limit)")
            sp.add_argument("--force", action="store_true", help="ignore the cache and ask again")
            sp.add_argument("--dry-run", action="store_true", help="show the prompt and the call count, call nothing")
            sp.add_argument("--work", default="work", help="working folder (cache, patches, reports)")

    u = sub.add_parser("unlinked", help="list lemmas that have no glossary entry yet")
    common(u)
    u.add_argument("--ndjson", nargs="+", required=True, help="chapterWords NDJSON file(s)")
    u.add_argument("--out", default="work/unlinked.json")
    u.add_argument("--no-glossary", action="store_true", help="do not compare with the glossary folder")
    u.set_defaults(fn=cmd_unlinked)

    e = sub.add_parser("enrich", help="Gemini writes DRAFT glossary entries -> patch files")
    common(e, ai=True)
    e.add_argument("--unlinked", default="work/unlinked.json")
    e.add_argument("--limit", type=int, default=0, help="only the first N lemmas (by frequency)")
    e.add_argument("--offset", type=int, default=0)
    e.add_argument("--min-count", type=int, default=1, help="skip lemmas seen fewer times")
    e.add_argument("--batch", type=int, default=8, help="lemmas per Gemini call")
    e.add_argument("--langs", default="en,hi,mr,gu", help="translation languages")
    e.add_argument("--dict", help="JSON {lemma: dictionary text} used as reference (e.g. from CDSL)")
    e.add_argument("--per-file", type=int, default=200, help="patches per output file")
    e.add_argument("--run-id")
    e.set_defaults(fn=cmd_enrich)

    l = sub.add_parser("lemmatize", help="Gemini splits verses into words (for texts DCS does not cover)")
    common(l, ai=True)
    l.add_argument("--samhitalaya", required=True, help="Samhitalaya export (.tar.gz / data.ndjson / folder)")
    l.add_argument("--code", required=True, help="samhitaCode, e.g. AH")
    l.add_argument("--chapters", help="comma list of chapter keys, e.g. AH-1-1,AH-1-2 (default: all)")
    l.add_argument("--limit-chapters", type=int, default=0, help="only the first N chapters (pilot)")
    l.add_argument("--skip-ndjson", nargs="*", help="DCS-built NDJSON file(s): their chapters are skipped")
    l.add_argument("--include-existing", action="store_true", help="also redo chapters found in --skip-ndjson")
    l.add_argument("--batch-verses", type=int, default=6)
    l.add_argument("--min-match", type=float, default=0.70, help="verse accepted only if words match the text (0-1)")
    l.add_argument("--out")
    l.set_defaults(fn=cmd_lemmatize)

    r = sub.add_parser("relink", help="fill empty entryId from the current glossary (no AI)")
    common(r)
    r.add_argument("--ndjson", required=True)
    r.add_argument("--out", help="default: overwrite the input")
    r.set_defaults(fn=cmd_relink)

    s = sub.add_parser("structure-gram", help="DCS 'Nom Sing Masc' -> vibhakti / vachana / linga fields (no AI)")
    s.add_argument("--ndjson", required=True)
    s.add_argument("--out", help="default: overwrite the input")
    s.set_defaults(fn=cmd_structure_gram)

    a = p.parse_args(argv)
    env = load_env(getattr(a, "env_file", ".env"))
    if hasattr(a, "koshalaya") and not a.koshalaya:
        a.koshalaya = os.environ.get("KOSHALAYA_DIR") or env.get("KOSHALAYA_DIR") or "."
    try:
        return int(a.fn(a) or 0)
    except KeyboardInterrupt:
        print("\ninterrupted - answers already received are cached; run the same command again to continue", file=sys.stderr)
        return 130
    except (OSError, ValueError, GeminiError) as ex:
        print(f"error: {ex}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
