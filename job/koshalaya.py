"""Koshalaya (Sanity) access for the automation jobs: settings, queries, glossary lookup, review drafts.

Koshalaya keeps ONE writer for glossary pages: your local `sanskrit_glossary.py`. These jobs only keep REVIEW DRAFTS
(`glossaryDraft` documents) and fill the empty `entryId` of `chapterWords` words. Settings: job/settings.env, secrets: GitHub / Cloudflare.
"""
import hashlib
import os
import unicodedata
from pathlib import Path

import requests

API = "2024-01-01"
POS = ["noun", "pronoun", "adjective", "numeral", "verb", "participle", "indeclinable", "upasarga",
       "nipata", "dhatu", "compound", "prefix", "suffix", "other"]
LINGA = ["masculine", "feminine", "neuter", "any"]
LANG_NAMES = {"en": "English", "hi": "Hindi", "mr": "Marathi", "gu": "Gujarati", "ta": "Tamil", "te": "Telugu",
              "kn": "Kannada", "ml": "Malayalam", "bn": "Bengali", "pa": "Punjabi", "or": "Odia", "ne": "Nepali"}
UPOS2POS = {"NOUN": "noun", "PROPN": "noun", "ADJ": "adjective", "VERB": "verb", "AUX": "verb", "PRON": "pronoun", "NUM": "numeral",
            "ADV": "indeclinable", "PART": "indeclinable", "ADP": "indeclinable", "CCONJ": "indeclinable", "SCONJ": "indeclinable",
            "INTJ": "indeclinable"}
DRAFT_TYPE = "glossaryDraft"


def log(*a):
    print(*a, flush=True)


def load_settings():
    """job/settings.env -> environment. A real environment variable wins (an empty one counts as not set)."""
    f = Path(__file__).resolve().parent / "settings.env"
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if not os.environ.get(k):
                os.environ[k] = v


load_settings()


def E(name, default=""):
    v = os.environ.get(name)
    return v if v else default


def nfc(s):
    return unicodedata.normalize("NFC", str(s or "")).strip()


def norm(w):
    """Devanagari letters only (like links.py of the Samhita repo)."""
    import re
    return "".join(re.findall(r"[\u0900-\u0963]", w or ""))


def variants(lemma):
    lemma = norm(lemma)
    out = [lemma]
    if lemma.endswith("\u094d") and len(lemma) > 2:
        out.append(lemma[:-1])
    return [x for x in out if x]


def strlist(v, maxn=6, maxlen=90):
    if isinstance(v, str):
        v = [v]
    out = []
    if isinstance(v, list):
        for x in v:
            s = " ".join(str(x).split())
            if s and s not in out and len(s) <= maxlen:
                out.append(s)
    return out[:maxn]


class Sanity:
    def __init__(self, prefix, need_write=False):
        self.name = prefix.title()
        self.pid = E(f"{prefix}_PROJECT_ID")
        self.ds = E(f"{prefix}_DATASET", "production")
        self.tok = E(f"{prefix}_TOKEN")
        self.enabled = bool(self.pid)

    def _h(self):
        return {"Authorization": f"Bearer {self.tok}"} if self.tok else {}

    def query(self, q, params=None):
        if not self.enabled:
            raise SystemExit(f"{self.name}: set the project id in job/settings.env or as a GitHub variable.")
        r = requests.post(f"https://{self.pid}.api.sanity.io/v{API}/data/query/{self.ds}", json={"query": q, "params": params or {}},
                          headers=self._h(), timeout=120)
        if r.status_code >= 400:
            raise RuntimeError(f"{self.name} query {r.status_code}: {r.text[:200]}")
        return r.json()["result"]

    def mutate(self, mutations):
        if any(m.get("createIfNotExists", {}).get("_type") == "glossaryDraft" for m in mutations):
            gone = set(self.query('*[_type == "draftArchive"].ids[]') or [])   # never re-create an archived draft
            mutations = [m for m in mutations if m.get("createIfNotExists", {}).get("_id") not in gone]
            if not mutations:
                return None
        if not self.tok:
            raise SystemExit(f"{self.name}: the token secret is missing (needs Editor rights to write).")
        for i in range(0, len(mutations), 50):
            r = requests.post(f"https://{self.pid}.api.sanity.io/v{API}/data/mutate/{self.ds}", headers=self._h(),
                              json={"mutations": mutations[i:i + 50]}, timeout=120)
            if r.status_code >= 400:
                raise RuntimeError(f"{self.name} mutate {r.status_code}: {r.text[:300]}")


def koshalaya():
    return Sanity("KOSHALAYA")


def samhitalay():
    return Sanity("SAMHITALAY")


class Lookup:
    """Looks lemmas up in glossaryPage.entries[] (lemma, entryId, pos), a batch at a time, with a cache."""

    def __init__(self, kosh=None):
        self.kosh = kosh or koshalaya()
        self.use_letter = True
        self.cache = {}
        self.enabled = self.kosh.enabled

    def lookup(self, lemmas):
        want = sorted({v for l in lemmas for v in variants(l)} - set(self.cache))
        for i in range(0, len(want), 150):
            chunk = want[i:i + 150]
            q = ('*[_type == "glossaryPage" && !(_id in path("drafts.**"))' + (' && letter in $letters' if self.use_letter else "")
                 + ']{"e": entries[lemma in $lemmas]{entryId, lemma, pos}}')
            try:
                rows = self.kosh.query(q, {"lemmas": chunk, "letters": sorted({x[0] for x in chunk})})
            except Exception as e:
                log(f"Koshalaya lookup failed ({' '.join(str(e).split())[:120]}); these words stay unlinked this run")
                continue
            found = {}
            for row in rows or []:
                for e in row.get("e") or []:
                    if e.get("entryId") and e.get("lemma"):
                        found.setdefault(e["lemma"], []).append({"entryId": e["entryId"], "pos": e.get("pos") or ""})
            for l in chunk:
                self.cache[l] = found.get(l, [])

    def hits(self, lemma):
        for v in variants(lemma):
            h = self.cache.get(v)
            if h is None:
                self.lookup([v])
                h = self.cache.get(v) or []
            if h:
                return h
        return []

    def exists(self, lemma):
        return bool(self.hits(lemma))

    def resolve(self, lemma, pos=""):
        """entryId when exactly one entry fits (same pos if there are several), else None."""
        hits = self.hits(lemma)
        if not hits:
            return None
        same = [h for h in hits if pos and h["pos"] == pos]
        ids = {h["entryId"] for h in (same or hits)}
        return next(iter(ids)) if len(ids) == 1 else None

    def probe(self):
        """Checks that a page's `letter` is the first letter of its lemmas, so the cheap query works."""
        if not self.enabled:
            log("Koshalaya: KOSHALAYA_PROJECT_ID is not set")
            return None
        try:
            rows = self.kosh.query('*[_type == "glossaryPage" && !(_id in path("drafts.**")) && count(entries) > 0][0...1]'
                                   '{letter, firstLemma, "e": entries[0...1]{entryId, lemma, pos}}')
        except Exception as e:
            log(f"Koshalaya probe failed ({' '.join(str(e).split())[:140]}): check KOSHALAYA_* settings")
            self.enabled = False
            return None
        if not rows:
            log("Koshalaya: no glossary pages found (empty dataset or wrong dataset name)")
            self.enabled = False
            return None
        lemma = ((rows[0].get("e") or [{}])[0]).get("lemma") or rows[0].get("firstLemma") or ""
        for letter_mode in (True, False):
            self.use_letter = letter_mode
            self.cache.clear()
            self.lookup([lemma])
            if self.cache.get(norm(lemma)):
                self.cache.clear()
                if not letter_mode:
                    log("Koshalaya: page `letter` is not the first letter of its lemmas; using the slower full scan")
                return True
        log("Koshalaya: could not find a known lemma; linking is off")
        self.enabled = False
        return False


def draft_id(lemma, scope=""):
    return "gdraft-" + hashlib.sha1(f"{scope}|{nfc(lemma)}".encode("utf-8")).hexdigest()[:16]


def merge_from(entry, kind, reviewer="", today=""):
    """A draft's `entry` -> the `merge` part of a `sanskrit_glossary.py patch` item.
    kind "new": a whole new term.  kind "add": items are only ADDED to an existing term (no field is overwritten)."""
    e = entry or {}
    src = "auto-draft (approved by a reviewer)" if reviewer else "auto-draft"
    merge = {}
    senses = []
    for s in e.get("senses") or []:
        row = {k: s[k] for k in ("artha", "domain", "translations") if s.get(k)}
        if row:
            row["source"] = s.get("source") or src
            senses.append(row)
    if senses:
        merge["senses"] = senses
    for k in ("vyakhya", "synonyms", "references"):
        if e.get(k):
            merge[k] = e[k]
    tags = list(e.get("tags") or [])
    if kind == "new":
        tags = ["auto-draft"] + tags
        merge["status"] = "reviewed" if reviewer else "draft"
        if e.get("pos"):
            merge["pos"] = e["pos"]
        g = {k: e[k] for k in ("linga", "anta") if e.get(k)}
        if g:
            merge["grammar"] = g
        if e.get("dhatu"):
            merge["mula_dhatu"] = [dict(d, source=d.get("source") or src) for d in e["dhatu"]]
        if e.get("vyutpatti"):
            merge["vyutpatti"] = [{"text": e["vyutpatti"], "source": src}]
        if e.get("translations"):
            merge["translations"] = e["translations"]
        if e.get("alt_spellings"):
            merge["alt_spellings"] = e["alt_spellings"]
        merge["notes"] = (e.get("note") or "Auto-written draft.") + (f" Approved by {reviewer} on {today}." if reviewer else " Unreviewed.")
    if tags:
        merge["tags"] = tags
    return merge
