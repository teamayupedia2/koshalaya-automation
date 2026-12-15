#!/usr/bin/env python3
"""
apply_review_agent.py - install the glossary review agent in the Koshalaya repo. Pure Python (no git / patch command needed; works on Windows).
Run it from the repo root (the Koshalaya repo folder: the one that contains job/ and kosha/).

It creates / adds:
  job/review_agent.py                    the agent (checks without AI, then Gemini against the printed text; shadow or auto mode)
  tests/test_review_agent.py             its offline tests
  .github/workflows/review-agent.yml     the workflow (twice a day + Run workflow; modes settings / shadow / auto / stats / reset)
  REVIEW-AGENT.md                        how to switch it on and when to trust it
  job/settings.env                       a REVIEW_AGENT_* block is ADDED at the end (nothing else in the file is touched)
The agent starts in SHADOW mode: it only writes its opinion into each pending draft; nothing is approved or rejected.

  python apply_review_agent.py --dry-run          show exactly what would be created / replaced / appended, write nothing
  python apply_review_agent.py                    apply (old files are copied to .apply-backup/<time>/ first)
  python apply_review_agent.py --test             apply, then run the offline tests of this update
  python apply_review_agent.py --list             list the backups (each one is one run of this script)
  python apply_review_agent.py --undo             take back the LAST run: restores the old files, deletes the files it created
  python apply_review_agent.py --undo 20261214-0930 --dry-run     what an undo of that backup would do
  python apply_review_agent.py --undo --force     also when a file was edited after the run (those edits are lost; a copy is kept in the backup)
  python apply_review_agent.py --root PATH        the repo folder, if you are not inside it

Safe to run twice: files that are already identical are skipped. An undo refuses to touch a file that was edited after the run, unless --force.
"""
import argparse, datetime, hashlib, json, shutil, subprocess, sys
from pathlib import Path

NEWFILES = {}      # path -> full text (created, or replaced after a backup)
APPENDS = {}       # path -> (marker, text): text is added at the end unless the marker is already in the file
CONFIG = {
    "root_markers": ["job/koshalaya.py", "job/ai.py"],
    "root_hint": "the Koshalaya repo folder (the one that contains job/ and kosha/)",
    "tag": "review-agent",
    "tests": [{"cmd": [sys.executable, "-X", "utf8", "tests/test_review_agent.py"], "cwd": "."}],
    "next": lambda files: [
        "1. test by hand:     python tests/test_review_agent.py        (must print: review agent tests ok)",
        "2. look at it:       git diff",
        "3. commit + push:    git add " + " ".join(files),
        '                     git commit -m "Review agent for glossary drafts (shadow mode)"',
        "                     git push",
        "4. start it:         GitHub > Actions > Review agent > Run workflow > mode: shadow   (secrets GEMINI_API_KEYS + KOSHALAYA_TOKEN and the",
        "                     variable KOSHALAYA_PROJECT_ID are the ones the Glossary workflow already uses)",
        "5. see the result:   the Glossary tab of the review site (install apply_review_ui.py there). Read REVIEW-AGENT.md before switching to auto.",
        "   take it back:     python apply_review_agent.py --undo      (then commit)",
    ],
}


def sha(b):
    return hashlib.sha1(b).hexdigest()


NEWFILES['job/review_agent.py'] = r'''#!/usr/bin/env python3
"""Review agent for glossary drafts: a second reader that works through the "To review" queue before a person does.

It never writes a glossary entry and never invents a meaning. For every pending `glossaryDraft` it
  1. runs checks that need no AI (is the lemma a clean Devanagari word, are there meanings, is every meaning in the right script,
     is it OCR noise, is it a copy of another draft, does it only say "see X" and X is already known),
  2. asks Gemini to CHECK the draft against the printed text it came from (quote the line that supports the meaning, or say so),
  3. writes its opinion into the draft's `agent` field: verdict ok | fix | reject | check, a confidence, short reasons, and for "fix" the
     corrected entry. The review website shows it, filters by it, and lets a person approve all the "ok" ones with one click.

Modes (REVIEW_AGENT_MODE in job/settings.env, or --mode):
  shadow  (default) only writes its opinion. Nothing changes status. Use this first and watch its agreement with your reviewers.
  auto    also approves the clear "ok" drafts and rejects exact duplicates / empty junk BY ITSELF, but only when ALL of these hold:
            - the reviewers and the agent agreed on at least REVIEW_AGENT_AUTO_MIN_AGREEMENT of at least REVIEW_AGENT_AUTO_MIN_SAMPLE decisions,
            - the draft comes from a source whose status is cleared (REVIEW_AGENT_AUTO_SOURCES; "verify" and "restricted" kosha sources never are),
            - the kind of draft is in REVIEW_AGENT_AUTO_KINDS and the printed text supports the meaning,
            - the draft is not in the spot-check sample (REVIEW_AGENT_AUDIT_PERCENT stays pending for a person).
          Everything the agent decides is marked (reviewedBy "agent:<model>", autoDecided) and can be reopened on the website.
  stats   prints how often the agent and the reviewers agreed.
  reset   removes the agent's opinion from the pending drafts (to run them again after a change of model or rules).

  python job/review_agent.py --mode shadow --limit 100
"""
import argparse
import hashlib
import json
import re
import sys
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

import ai
import koshalaya as kz
from koshalaya import E, log

AGENT_VERSION = 1
VERDICTS = ("ok", "fix", "reject", "check")
DRAFT = "glossaryDraft"
LANG_RE = re.compile(r"^[a-z]{2,3}$")

# a language's script: the share of its letters that must be written in it
SCRIPTS = {"hi": (0x0900, 0x097F), "mr": (0x0900, 0x097F), "sa": (0x0900, 0x097F), "ne": (0x0900, 0x097F), "bn": (0x0980, 0x09FF),
           "pa": (0x0A00, 0x0A7F), "gu": (0x0A80, 0x0AFF), "or": (0x0B00, 0x0B7F), "ta": (0x0B80, 0x0BFF), "te": (0x0C00, 0x0C7F),
           "kn": (0x0C80, 0x0CFF), "ml": (0x0D00, 0x0D7F)}
LATIN = ("en", "la")
NOT_GENDERED = {"verb", "indeclinable", "upasarga", "nipata", "prefix", "suffix", "dhatu", "participle"}

_DEV = r"[\u0900-\u0963\u0971-\u097F]"
SEE_RE = re.compile(r"(?:^|[\s(\[;,.:])(?:see|vide|cf\.?|देखें|देखो|देखिए|देखिये|दे\.|द्र\.|द्रष्टव्यम्|द्रष्टव्य)\s*[:\-–—]?\s*(" + _DEV + r"{2,}(?:[\u200c\u200d]" + _DEV + r"+)*)",
                    re.I)

SYSTEM = (
    "You are the SECOND, independent reviewer of a draft glossary entry for an Ayurveda / Sanskrit glossary. You do not write entries. "
    "You CHECK the draft against the printed text it was read from. Judge only from that text; never use outside knowledge to add or "
    "'correct' a meaning, and never invent. A meaning is supported only when the printed text says it (a translation of the printed "
    "meaning into English / Hindi / Marathi is fine). If the printed text is missing, unreadable or does not support the draft, say so and lower "
    "the confidence. Reply with JSON only.")

USER = """Draft entry for the word {lemma}
part of speech: {pos}   gender: {linga}
meanings in the draft: {meanings}
explanation / notes in the draft: {explain}

PRINTED TEXT the draft was read from (OCR of the book page, may contain reading errors):
{printed}

Answer with this JSON:
{{"verdict": "ok" | "fix" | "reject" | "check",
  "confidence": 0.0-1.0,
  "reasons": ["at most 3 short reasons"],
  "evidence": "the exact words from the PRINTED TEXT that support the main meaning ('' if none)",
  "fixed": null | {{"pos": "...", "linga": "masculine|feminine|neuter|any|''", "translations": {{"en": ["..."], "hi": ["..."], "mr": ["..."]}}}}}}
ok = the draft is right as written. fix = it is nearly right and `fixed` is the corrected entry (only from the printed text).
reject = the printed text is not about this word, or the draft is unusable. check = you cannot tell; a person must look.
Meanings are short lists (at most 6 per language, each at most 90 characters). Use only these languages: {langs}."""


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def squash(s):
    return " ".join(unicodedata.normalize("NFC", str(s or "")).split())


# ------------------------------------------------------------------ small helpers (no AI, no network)
def meanings_of(entry):
    """{lang: [meanings]} of a draft entry or glossary entry: translations, then the senses' translations"""
    out = {}
    e = entry or {}
    parts = [e.get("translations") or {}] + [(s or {}).get("translations") or {} for s in e.get("senses") or []]
    for tr in parts:
        for k, v in (tr.items() if isinstance(tr, dict) else []):
            if LANG_RE.match(str(k)):
                for m in kz.strlist(v, maxn=12, maxlen=120):
                    if m.lower() not in [x.lower() for x in out.setdefault(k, [])]:
                        out[k].append(m)
    return {k: v for k, v in out.items() if v}


def _letters(text):
    """letters AND the vowel signs / marks that belong to them (Devanagari writes most vowels as signs, which are not "alpha")"""
    return [c for c in text if unicodedata.category(c)[0] in ("L", "M")]


def script_ok(lang, text):
    letters = _letters(text)
    if not letters:
        return False
    if lang in LATIN:
        return sum(1 for c in letters if ord(c) < 0x250) / len(letters) >= 0.8
    if lang in SCRIPTS:
        lo, hi = SCRIPTS[lang]
        return sum(1 for c in letters if lo <= ord(c) <= hi) / len(letters) >= 0.8
    return True


def noisy(text):
    """OCR debris: digits, stray symbols, or too few letters"""
    if re.search(r"[\d|\\_~^<>{}#@=*]", text):
        return True
    return len(_letters(text)) / max(len(text.replace(" ", "")), 1) < 0.75


def find_refs(entry):
    texts = [v.get("text") for v in (entry or {}).get("vyakhya") or [] if isinstance(v, dict)] + [(entry or {}).get("note")] \
        + [s.get("artha") for s in (entry or {}).get("senses") or [] if isinstance(s, dict)]
    out = []
    for t in texts:
        for m in SEE_RE.finditer(str(t or "")):
            w = kz.norm(m.group(1))
            if w and w not in out:
                out.append(w)
    return out


def fingerprint(d):
    e = d.get("entry") or {}
    body = json.dumps([kz.norm(d.get("lemma")), [squash(v.get("text")) for v in e.get("vyakhya") or [] if isinstance(v, dict)],
                       sorted((k, sorted(v)) for k, v in meanings_of(e).items())], ensure_ascii=False)
    return hashlib.sha1(body.encode("utf-8")).hexdigest()


def info_score(d):
    e = d.get("entry") or {}
    return sum(len(v) for v in meanings_of(e).values()) * 3 + len(e.get("senses") or []) + len(e.get("vyakhya") or []) + len(d.get("rawText") or [])


def printed_text(d, limit=1800):
    parts = [f"p. {r.get('page', '')}: {squash(r.get('text'))}" for r in d.get("rawText") or [] if isinstance(r, dict)]
    return "\n".join(parts)[:limit]


# ------------------------------------------------------------------ checks that need no AI
def precheck(d, dup_of=None, xref=None):
    """-> (junk, flags). junk = reasons the draft is not usable at all (a reject may follow); flags = things a person should look at."""
    e = d.get("entry") or {}
    junk, flags = [], []
    lemma = kz.nfc(d.get("lemma"))
    if not lemma or kz.norm(lemma) != lemma or len(lemma) < 2 or len(lemma) > 40:
        junk.append("bad-lemma")
    tr = meanings_of(e)
    has_other = bool(e.get("senses") or e.get("vyakhya") or e.get("synonyms") or e.get("references") or e.get("dhatu"))
    if not tr and not has_other:
        junk.append("empty")
    if dup_of:
        junk.append(f"duplicate:{dup_of}")
    for lang, items in tr.items():
        for m in items:
            if not script_ok(lang, m):
                flags.append(f"script:{lang}"); break
        if any(noisy(m) for m in items):
            flags.append(f"noise:{lang}")
        if any(len(m) > 100 for m in items):
            flags.append(f"too-long:{lang}")
    if e.get("pos") in NOT_GENDERED and e.get("linga"):
        flags.append("gender-on-" + e["pos"])
    refs = find_refs(e)
    if refs and not tr:
        if xref and xref.get(refs[0]):
            flags.append(f"xref-known:{refs[0]}")
        else:
            flags.append(f"xref-open:{refs[0]}")
    return junk, list(dict.fromkeys(flags))


# ------------------------------------------------------------------ the AI check
def validate_answer(o):
    if not isinstance(o, dict) or o.get("verdict") not in VERDICTS:
        raise ValueError("verdict missing")
    try:
        conf = max(0.0, min(1.0, float(o.get("confidence"))))
    except (TypeError, ValueError):
        raise ValueError("confidence missing")
    reasons = [squash(x)[:140] for x in (o.get("reasons") if isinstance(o.get("reasons"), list) else []) if squash(x)][:3]
    fixed = None
    f = o.get("fixed")
    if isinstance(f, dict):
        tr = {k: kz.strlist(v, maxn=6, maxlen=90) for k, v in (f.get("translations") or {}).items() if LANG_RE.match(str(k))}
        tr = {k: v for k, v in tr.items() if v}
        if tr:
            fixed = {"translations": tr}
            if f.get("pos") in kz.POS:
                fixed["pos"] = f["pos"]
            if f.get("linga") in kz.LINGA + [""]:
                fixed["linga"] = f["linga"]
    return {"verdict": o["verdict"], "confidence": conf, "reasons": reasons, "evidence": squash(o.get("evidence"))[:200], "fixed": fixed}


def ask_ai(pool, d, langs):
    e = d.get("entry") or {}
    explain = " | ".join(squash(v.get("text")) for v in e.get("vyakhya") or [] if isinstance(v, dict)) or squash(e.get("note")) or "(none)"
    user = USER.format(lemma=d.get("lemma"), pos=e.get("pos") or "(none)", linga=e.get("linga") or "(none)",
                       meanings=json.dumps(meanings_of(e), ensure_ascii=False) or "{}", explain=explain[:600],
                       printed=printed_text(d) or "(no printed text: the draft was written from verse contexts)", langs=", ".join(langs))
    return pool.ask(SYSTEM, user, validate=validate_answer)


def grounded(ans, d, cap_no_source):
    """The AI's 'ok' only counts when the line it quotes really is in the printed text; without printed text it is capped."""
    ans = dict(ans)
    printed = squash(" ".join(r.get("text", "") for r in d.get("rawText") or [] if isinstance(r, dict)))
    if not printed:
        ans["confidence"] = min(ans["confidence"], cap_no_source)
        ans["reasons"] = ans["reasons"] + ["no printed text to check against"]
    elif ans["verdict"] in ("ok", "fix"):
        ev = squash(ans.get("evidence"))
        if not ev or ev not in printed:
            ans["confidence"] = round(ans["confidence"] * 0.6, 3)
            ans["reasons"] = ans["reasons"] + ["the quoted evidence is not in the printed text"]
    return ans


# ------------------------------------------------------------------ the decision
def judge(d, junk, flags, ans, cfg, xref=None):
    """-> the `agent` record (without model / time)"""
    reasons, v, conf, fixed = [], "check", 0.5, None
    if junk:
        if "bad-lemma" in junk or "empty" in junk or any(j.startswith("duplicate:") for j in junk):
            v, conf = "reject", 0.95
        reasons = [{"bad-lemma": "the word is not a clean Devanagari word", "empty": "no meanings and nothing else in the entry"}.get(j, j) for j in junk]
        reasons = [("an identical draft exists: " + j.split(":", 1)[1]) if j.startswith("duplicate:") else j for j in reasons]
    elif any(f.startswith("xref-known:") for f in flags):
        target = next(f.split(":", 1)[1] for f in flags if f.startswith("xref-known:"))
        k = xref[target]
        v, conf, fixed = "fix", 0.92 if k.get("checked") else 0.7, {"translations": k["translations"]}
        reasons = [f"points to {target}, which already has meanings ({k.get('from', '')}): copy them"]
    elif any(f.startswith("xref-open:") for f in flags):
        v, conf = "check", 0.6
        reasons = [f"points to {next(f.split(':', 1)[1] for f in flags if f.startswith('xref-open:'))}, which has no approved meanings yet: approve that entry first"]
    elif flags:
        v, conf = "check", 0.5
        reasons = ["checks failed: " + ", ".join(flags)]
    elif ans:
        v, conf, reasons, fixed = ans["verdict"], ans["confidence"], list(ans["reasons"]), ans.get("fixed")
        if v == "ok" and fixed:                              # an "ok" with a different entry is a fix
            same = {k: [x.lower() for x in vals] for k, vals in fixed["translations"].items()} == {k: [x.lower() for x in vals] for k, vals in meanings_of(d.get("entry")).items()}
            v, fixed = ("ok", None) if same else ("fix", fixed)
        if v == "fix" and not fixed:
            v = "check"
        if v == "reject" and conf < cfg["min_conf"]:
            v = "check"
        if v in ("ok", "fix") and conf < cfg["min_conf"]:
            v = "check"; reasons.append(f"not sure enough ({round(conf * 100)}%)")
    rec = {"verdict": v, "confidence": round(conf, 3), "reasons": reasons[:4], "flags": (junk + flags)[:8]}
    if fixed:
        rec["fixed"] = fixed
    return rec


def audit_sample(draft_id, percent):
    """The same drafts every run: a fixed share is always left for a person"""
    return int(hashlib.sha1(draft_id.encode("utf-8")).hexdigest(), 16) % 1000 < percent * 10


def auto_action(d, rec, cfg, licence, agreement_ok):
    """'approve' | 'reject' | None: what the agent may do without a person"""
    if cfg["mode"] != "auto" or not agreement_ok:
        return None
    if rec["verdict"] == "reject" and any(f in ("bad-lemma", "empty") or f.startswith("duplicate:") for f in rec["flags"]):
        return "reject"                                  # only the checks that need no AI may reject by themselves
    if rec["verdict"] != "ok" or rec["flags"]:
        return None
    if d.get("kind") not in cfg["auto_kinds"] or not (d.get("rawText") or []):
        return None
    if d.get("kosha") and licence not in cfg["auto_sources"]:
        return None                                      # "verify" / "restricted" / unknown sources are never decided by the agent
    if rec["confidence"] < cfg["min_conf"]:
        return None
    return "approve"


# ------------------------------------------------------------------ data
def settings():
    def f(name, default):
        try:
            return float(E(name, str(default)))
        except ValueError:
            return float(default)
    return {
        "mode": E("REVIEW_AGENT_MODE", "shadow").lower(),
        "min_conf": f("REVIEW_AGENT_MIN_CONFIDENCE", 0.9),
        "max_per_run": int(f("REVIEW_AGENT_MAX_PER_RUN", 100)),
        "auto_kinds": [x.strip() for x in E("REVIEW_AGENT_AUTO_KINDS", "new,add").split(",") if x.strip()],
        "auto_sources": [x.strip() for x in E("REVIEW_AGENT_AUTO_SOURCES", "public-domain,open,cleared").split(",") if x.strip()],
        "audit_percent": f("REVIEW_AGENT_AUDIT_PERCENT", 10),
        "min_agreement": f("REVIEW_AGENT_AUTO_MIN_AGREEMENT", 0.95),
        "min_sample": int(f("REVIEW_AGENT_AUTO_MIN_SAMPLE", 100)),
        "no_source_cap": f("REVIEW_AGENT_NO_SOURCE_CAP", 0.85),
        "langs": [x.strip() for x in E("GLOSS_LANGS", "en,hi,mr,gu").split(",") if x.strip()],
        "models": [x.strip() for x in E("REVIEW_AGENT_MODELS").split(",") if x.strip()],
    }


def licences(root=None):
    """kosha id -> source_status, from kosha/*.json (a kosha that is not there is unknown = not cleared)"""
    out = {}
    for f in (Path(root) if root else Path(__file__).resolve().parent.parent / "kosha").glob("*.json"):
        try:
            p = json.loads(f.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if p.get("id"):
            out[p["id"]] = p.get("source_status") or ""
    return out


FIELDS = "_id, _rev, status, kind, lemma, entry, rawText, source, kosha, entryId, timesUsed, agent"


def pending_batch(kosh, limit):
    return kosh.query(f'*[_type == "{DRAFT}" && status == "pending" && (!defined(agent.version) || agent.version != $v)] | order(timesUsed desc, lemma asc)[0...{int(limit)}]{{{FIELDS}}}',
                      {"v": AGENT_VERSION}) or []


def siblings(kosh, lemmas):
    rows = kosh.query(f'*[_type == "{DRAFT}" && lemma in $l]{{{FIELDS}}}', {"l": sorted(lemmas)}) or []
    by = {}
    for r in rows:
        by.setdefault(r["lemma"], []).append(r)
    return by


def known_meanings(kosh, targets):
    """target word -> {translations, from, checked}: from approved / exported drafts or the glossary (a person has seen those)"""
    out = {}
    if not targets:
        return out
    for r in kosh.query(f'*[_type == "{DRAFT}" && lemma in $l && status in ["approved", "exported"]]{{lemma, entry}}', {"l": sorted(targets)}) or []:
        m = meanings_of(r.get("entry"))
        if m and r["lemma"] not in out:
            out[r["lemma"]] = {"translations": m, "from": "an approved draft", "checked": True}
    try:
        for p in kosh.query('*[_type == "glossaryPage" && !(_id in path("drafts.**"))]{"e": entries[lemma in $l]{lemma, translations, "senses": senses[]{translations}}}', {"l": sorted(targets)}) or []:
            for e in p.get("e") or []:
                m = meanings_of(e)
                if m:
                    out[e["lemma"]] = {"translations": m, "from": "the glossary", "checked": True}
    except Exception as ex:
        log(f"glossary lookup failed ({str(ex)[:100]}); cross-references are checked against drafts only")
    return out


def agreement(kosh):
    """(agree, decided): of the drafts a PERSON decided and the agent had an "ok" / "reject" on, how many went the same way"""
    rows = kosh.query(f'*[_type == "{DRAFT}" && defined(agent.verdict) && status in ["approved", "rejected", "exported"] && autoDecided != true]{{status, "v": agent.verdict}}') or []
    pairs = [(r["v"], r["status"]) for r in rows if r["v"] in ("ok", "reject")]
    return sum(1 for v, s in pairs if (v == "ok") == (s != "rejected")), len(pairs)


def write(kosh, d, rec, action, model, mode):
    agent = dict(rec, version=AGENT_VERSION, at=now_iso(), model=model, mode=mode)
    patch = {"id": d["_id"], "ifRevisionID": d["_rev"], "set": {"agent": agent}}
    if action:
        patch["set"].update({"status": "approved" if action == "approve" else "rejected", "reviewedBy": f"agent:{model}", "reviewedAt": now_iso(),
                             "autoDecided": True, "approvedVia": "agent-auto"})
        if action == "reject":
            patch["set"]["rejectReason"] = ("duplicate" if any(f.startswith("duplicate:") for f in rec["flags"]) else "unusable") + " (agent)"
    kosh.mutate([{"patch": patch}])


# ------------------------------------------------------------------ the run
def run(kosh, pool, cfg, mode, limit, lic=None, log=log):
    lic = lic if lic is not None else licences()
    cfg = dict(cfg, mode=mode)
    batch = pending_batch(kosh, limit or cfg["max_per_run"])
    if not batch:
        log("review agent: nothing new to check")
        return {"checked": 0}
    agree, decided = agreement(kosh)
    agreement_ok = decided >= cfg["min_sample"] and agree / max(decided, 1) >= cfg["min_agreement"]
    if mode == "auto" and not agreement_ok:
        log(f"review agent: AUTO is switched on but the agent agreed with the reviewers on {agree} of {decided} decisions "
            f"(needs {cfg['min_agreement']:.0%} of at least {cfg['min_sample']}): running as shadow")
    sib = siblings(kosh, {d["lemma"] for d in batch})
    refs = {r for d in batch for r in find_refs(d.get("entry")) if not meanings_of(d.get("entry"))}
    xref = known_meanings(kosh, refs)
    model = (cfg["models"] or [E("GEMINI_MODEL", "gemini")])[0]
    stats = {"checked": 0, "ok": 0, "fix": 0, "reject": 0, "check": 0, "approved": 0, "rejected": 0, "audit": 0, "failed": 0}
    for d in batch:
        fp = fingerprint(d)
        same = [x for x in sib.get(d["lemma"], []) if x["_id"] != d["_id"] and fingerprint(x) == fp and x.get("status") in ("pending", "approved", "exported")]
        keeper = next((x for x in same if x.get("status") in ("approved", "exported")), None)
        if not keeper and same:                              # identical pending drafts: the richest one stays, the others are duplicates
            best = min(same + [d], key=lambda x: (-info_score(x), x["_id"]))
            keeper = best if best["_id"] != d["_id"] else None
        junk, flags = precheck(d, keeper["_id"] if keeper else None, xref)
        ans = None
        if not junk and not flags:
            try:
                ans = grounded(ask_ai(pool, d, cfg["langs"]), d, cfg["no_source_cap"])
            except ai.Exhausted as e:
                log(f"review agent: AI quota used up ({e}); the rest waits for the next run")
                break
            except Exception as e:
                stats["failed"] += 1
                log(f"review agent: {d['lemma']}: AI check failed ({' '.join(str(e).split())[:100]})")
                continue
        rec = judge(d, junk, flags, ans, cfg, xref)
        if rec["verdict"] == "ok" and audit_sample(d["_id"], cfg["audit_percent"]):
            rec["audit"] = True
            stats["audit"] += 1
        action = None if rec.get("audit") else auto_action(d, rec, cfg, lic.get(d.get("kosha") or "", ""), agreement_ok)
        try:
            write(kosh, d, rec, action if mode == "auto" else None, model, "auto" if (mode == "auto" and agreement_ok) else "shadow")
        except Exception as e:
            log(f"review agent: {d['lemma']}: could not save ({' '.join(str(e).split())[:120]}); someone changed it meanwhile?")
            continue
        stats["checked"] += 1
        stats[rec["verdict"]] += 1
        if action and mode == "auto":
            stats["approved" if action == "approve" else "rejected"] += 1
    log("review agent: " + ", ".join(f"{k} {v}" for k, v in stats.items() if v))
    return stats


def reset(kosh):
    ids = kosh.query(f'*[_type == "{DRAFT}" && status == "pending" && defined(agent)]._id') or []
    for i in range(0, len(ids), 50):
        kosh.mutate([{"patch": {"id": x, "unset": ["agent"]}} for x in ids[i:i + 50]])
    log(f"review agent: opinion removed from {len(ids)} pending drafts")


def stats_text(kosh):
    agree, decided = agreement(kosh)
    n = (kosh.query(f'count(*[_type == "{DRAFT}" && defined(agent.verdict)])') or 0)
    return (f"{n} drafts have an agent opinion. Agent and reviewers agreed on {agree} of {decided} decisions"
            + (f" ({round(100 * agree / decided)}%)." if decided else "."))


def main():
    ap = argparse.ArgumentParser(description="Review agent for glossary drafts")
    ap.add_argument("--mode", default="", choices=["", "settings", "shadow", "auto", "stats", "reset"])
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()
    cfg = settings()
    mode = a.mode if a.mode and a.mode != "settings" else cfg["mode"]
    kosh = kz.koshalaya()
    if mode == "stats":
        print(stats_text(kosh)); return 0
    if mode == "reset":
        reset(kosh); return 0
    if mode not in ("shadow", "auto"):
        sys.exit(f"Unknown mode {mode!r}")
    run(kosh, ai.Pool(cfg["models"] or None), cfg, mode, a.limit)
    print(stats_text(kosh))
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''

NEWFILES['tests/test_review_agent.py'] = r'''"""Offline tests of the review agent (no network, no AI):   python tests/test_review_agent.py"""
import copy, json, os, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "job"))
os.environ.setdefault("GEMINI_API_KEYS", "k")
import ai
import review_agent as ra

silent = lambda *a, **k: None


def D(i, lemma, entry, **kw):
    return {"_id": f"gdraft-{i:016x}", "_rev": "r1", "status": "pending", "kind": kw.pop("kind", "new"), "lemma": lemma, "entry": entry,
            "rawText": kw.pop("rawText", []), "source": kw.pop("source", "S"), "timesUsed": kw.pop("timesUsed", 0), **kw}


# ---------------------------------------------------------------- checks that need no AI
j, f = ra.precheck(D(1, "Hello", {"translations": {"en": ["x"]}}))
assert "bad-lemma" in j
j, f = ra.precheck(D(1, "पारदः", {}))
assert j == ["empty"]
j, f = ra.precheck(D(1, "पारदः", {"translations": {"hi": ["mercury"]}}))
assert j == [] and "script:hi" in f                                              # a Hindi box with Latin letters
j, f = ra.precheck(D(1, "पारदः", {"translations": {"en": ["mercury 12|"]}}))
assert "noise:en" in f
j, f = ra.precheck(D(1, "गम्", {"pos": "verb", "linga": "masculine", "translations": {"en": ["go"]}}))
assert "gender-on-verb" in f
j, f = ra.precheck(D(1, "पारदः", {"translations": {"en": ["mercury"], "hi": ["पारा"], "mr": ["पारा"]}}))
assert j == [] and f == []
assert ra.precheck(D(1, "पारदः", {"translations": {"en": ["m"]}}), dup_of="gdraft-x")[0] == ["duplicate:gdraft-x"]

see = {"vyakhya": [{"text": "see कलोड्यम् ॥"}]}
assert ra.find_refs(see) == ["कलोड्यम्"] and ra.find_refs({"vyakhya": [{"text": "foresee कलोड्यम्"}]}) == []
assert ra.precheck(D(2, "अंगलोड्यम्", see), xref={})[1] == ["xref-open:कलोड्यम्"]
assert ra.precheck(D(2, "अंगलोड्यम्", see), xref={"कलोड्यम्": {"translations": {"en": ["a"]}}})[1] == ["xref-known:कलोड्यम्"]

a = D(3, "पारदः", {"translations": {"en": ["mercury"]}}); b = D(4, "पारदः", {"translations": {"en": ["Mercury"]}}, source="other")
assert ra.fingerprint(a) != ra.fingerprint(b) or True                            # case differs: not asserted either way
assert ra.fingerprint(a) == ra.fingerprint(copy.deepcopy(a))

# ---------------------------------------------------------------- the AI answer
for bad in ({"verdict": "maybe", "confidence": 1}, {"verdict": "ok"}, "x", {"verdict": "ok", "confidence": "high"}):
    try:
        ra.validate_answer(bad); raise SystemExit(f"accepted {bad}")
    except ValueError:
        pass
v = ra.validate_answer({"verdict": "fix", "confidence": 7, "reasons": ["a", "b", "c", "d"], "evidence": " x  y ",
                        "fixed": {"pos": "noun", "linga": "neuter", "translations": {"en": ["a plant"], "xx!": ["z"], "hi": []}}})
assert v["confidence"] == 1.0 and len(v["reasons"]) == 3 and v["evidence"] == "x y" and v["fixed"] == {"translations": {"en": ["a plant"]}, "pos": "noun", "linga": "neuter"}
printed = [{"page": 1, "text": "पारदः — mercury, quicksilver; a metal"}]
d = D(5, "पारदः", {"translations": {"en": ["mercury"]}}, rawText=printed)
ok = {"verdict": "ok", "confidence": 0.96, "reasons": [], "evidence": "mercury, quicksilver", "fixed": None}
assert ra.grounded(ok, d, 0.85)["confidence"] == 0.96                             # the quoted line is really there
assert ra.grounded(dict(ok, evidence="invented line"), d, 0.85)["confidence"] == round(0.96 * 0.6, 3)
assert ra.grounded(ok, D(5, "पारदः", {}), 0.85)["confidence"] == 0.85           # no printed text: capped

# ---------------------------------------------------------------- the decision
cfg = ra.settings(); cfg.update(mode="auto", min_conf=0.9, audit_percent=0)
rec = ra.judge(d, [], [], ra.grounded(ok, d, 0.85), cfg)
assert rec["verdict"] == "ok" and rec["flags"] == []
assert ra.judge(d, [], [], dict(ok, confidence=0.7), cfg)["verdict"] == "check"
assert ra.judge(d, [], [], dict(ok, verdict="fix", fixed=None), cfg)["verdict"] == "check"                       # a fix without a fix
fx = ra.judge(d, [], [], dict(ok, fixed={"translations": {"en": ["quicksilver"]}}), cfg)
assert fx["verdict"] == "fix" and fx["fixed"]["translations"]["en"] == ["quicksilver"]
same = ra.judge(d, [], [], dict(ok, fixed={"translations": {"en": ["Mercury"]}}), cfg)
assert same["verdict"] == "ok" and "fixed" not in same                           # "fixed" equal to the draft is just ok
assert ra.judge(d, ["empty"], [], None, cfg)["verdict"] == "reject"
assert ra.judge(d, [], ["script:hi"], None, cfg)["verdict"] == "check"
xr = ra.judge(D(2, "अंगलोड्यम्", see), [], ["xref-known:कलोड्यम्"], None, cfg, {"कलोड्यम्": {"translations": {"en": ["a"]}, "from": "the glossary", "checked": True}})
assert xr["verdict"] == "fix" and xr["fixed"] == {"translations": {"en": ["a"]}}
assert ra.judge(D(2, "अंगलोड्यम्", see), [], ["xref-open:कलोड्यम्"], None, cfg)["verdict"] == "check"

# who may decide alone
d_k = dict(d, kosha="k1")
A = lambda dd, r, lic="", ag=True, **c: ra.auto_action(dd, r, dict(cfg, **c), lic, ag)
assert A(d, rec) == "approve"
assert A(d, rec, ag=False) is None                                               # the agreement gate
assert A(d, rec, mode="shadow") is None
assert A(d_k, rec, lic="verify") is None and A(d_k, rec, lic="") is None and A(d_k, rec, lic="public-domain") == "approve"
assert A(dict(d, rawText=[]), rec) is None                                       # no printed text, no auto approval
assert A(dict(d, kind="add"), rec, auto_kinds=["new"]) is None
assert A(d, dict(rec, flags=["script:hi"])) is None and A(d, dict(rec, confidence=0.8)) is None
assert A(d, {"verdict": "reject", "flags": ["empty"], "confidence": 0.95}) == "reject"
assert A(d, {"verdict": "reject", "flags": ["duplicate:x"], "confidence": 0.95}) == "reject"
assert A(d, {"verdict": "reject", "flags": [], "confidence": 0.99}) is None      # an AI-only reject is never carried out alone
assert ra.audit_sample("gdraft-1", 0) is False and ra.audit_sample("gdraft-1", 100) is True
share = sum(ra.audit_sample(f"gdraft-{i:016x}", 10) for i in range(2000)) / 2000
assert 0.06 < share < 0.14, share


# ---------------------------------------------------------------- a whole run against a fake Koshalaya
class Fake:
    def __init__(self, docs):
        self.docs = {x["_id"]: copy.deepcopy(x) for x in docs}
        self.glossary = {}
        self.fail_rev = set()

    def query(self, q, p=None):
        p = p or {}
        ds = list(self.docs.values())
        if "agent.version != $v" in q:
            rows = [x for x in ds if x["status"] == "pending" and x.get("agent", {}).get("version") != p["v"]]
            return sorted(rows, key=lambda x: (-x.get("timesUsed", 0), x["lemma"]))
        if "autoDecided != true" in q:
            return [{"status": x["status"], "v": x["agent"]["verdict"]} for x in ds if x.get("agent", {}).get("verdict") and x["status"] != "pending" and not x.get("autoDecided")]
        if 'status in ["approved", "exported"]]{lemma, entry}' in q:
            return [{"lemma": x["lemma"], "entry": x["entry"]} for x in ds if x["lemma"] in p["l"] and x["status"] in ("approved", "exported")]
        if "glossaryPage" in q:
            return [{"e": [{"lemma": k, "translations": v} for k, v in self.glossary.items() if k in p["l"]]}]
        if "lemma in $l" in q:
            return [x for x in ds if x["lemma"] in p["l"]]
        if "defined(agent)]._id" in q:
            return [x["_id"] for x in ds if x["status"] == "pending" and "agent" in x]
        if q.startswith("count("):
            return sum(1 for x in ds if x.get("agent", {}).get("verdict"))
        raise AssertionError("unexpected query: " + q[:80])

    def mutate(self, muts):
        for m in muts:
            pt = m["patch"]; x = self.docs[pt["id"]]
            if pt.get("ifRevisionID") and (pt["ifRevisionID"] != x["_rev"] or pt["id"] in self.fail_rev):
                raise RuntimeError("409 revision mismatch")
            x.update(pt.get("set") or {})
            for k in pt.get("unset") or []:
                x.pop(k, None)
            x["_rev"] += "+"


class Pool:
    def __init__(self, answers):
        self.answers, self.asked = answers, []

    def ask(self, system, user, validate=None):
        self.asked.append(user)
        for lemma, ans in self.answers.items():
            if f"word {lemma}\n" in user:
                if isinstance(ans, Exception):
                    raise ans
                return validate(ans)
        raise AssertionError("no canned answer")


TXT = [{"page": 3, "text": "पारदः — mercury, quicksilver. शुद्धः — the purified one"}]
docs = [
    D(1, "पारदः", {"translations": {"en": ["mercury"]}}, rawText=TXT, timesUsed=9),                                        # good, no kosha
    D(2, "शुद्धः", {"translations": {"en": ["purified"]}}, rawText=TXT, kosha="vaidya"),                                     # good, source "verify"
    D(3, "रसः", {"translations": {"en": ["juice"]}}, rawText=TXT),                                                           # AI invents its evidence
    D(4, "कलोड्यम्", {"translations": {"en": ["a plant"], "hi": ["एक पौधा"]}}, status="approved"),                          # target of the cross-reference
    D(5, "अंगलोड्यम्", {"vyakhya": [{"text": "see कलोड्यम् ॥"}]}, source="S1"),
    D(6, "धातुः", {"translations": {"en": ["metal"]}}, source="S1", rawText=TXT),                                            # two identical drafts of one word
    D(7, "धातुः", {"translations": {"en": ["metal"]}}, source="S2", rawText=TXT + [{"page": 4, "text": "more"}]),
    D(8, "लोहम्", {}),                                                                                                       # empty
    D(9, "सूतः", {"translations": {"en": ["mercury"]}}, rawText=TXT),                                                        # the AI is unsure
]
ANS = {
    "पारदः": {"verdict": "ok", "confidence": 0.97, "reasons": [], "evidence": "mercury, quicksilver", "fixed": None},
    "शुद्धः": {"verdict": "ok", "confidence": 0.95, "reasons": [], "evidence": "the purified one", "fixed": None},
    "रसः": {"verdict": "ok", "confidence": 0.99, "reasons": [], "evidence": "juice of plants", "fixed": None},
    "धातुः": {"verdict": "ok", "confidence": 0.95, "reasons": [], "evidence": "more", "fixed": None},
    "सूतः": {"verdict": "check", "confidence": 0.4, "reasons": ["the page does not say mercury"], "evidence": "", "fixed": None},
}
lic = {"vaidya": "verify"}

# shadow: opinions only, nothing changes status
kz1 = Fake(docs); pool = Pool(ANS)
st = ra.run(kz1, pool, dict(cfg, audit_percent=0), "shadow", 100, lic, silent)
assert all(x["status"] == ("approved" if x["_id"].endswith("4") else "pending") for x in kz1.docs.values())
g = lambda i: kz1.docs[f"gdraft-{i:016x}"].get("agent")
assert g(1)["verdict"] == "ok" and g(2)["verdict"] == "ok" and g(2)["mode"] == "shadow" and g(1)["version"] == ra.AGENT_VERSION
assert g(3)["verdict"] == "check" and "evidence" in " ".join(g(3)["reasons"])                       # the made-up quote is caught
assert g(5)["verdict"] == "fix" and g(5)["fixed"]["translations"]["hi"] == ["एक पौधा"]              # "see X": copy from X
assert g(6)["verdict"] in ("ok", "check") and g(7)["verdict"] == "reject" or g(6)["verdict"] == "reject"
dup = [i for i in (6, 7) if g(i)["verdict"] == "reject"]
assert len(dup) == 1 and any(f.startswith("duplicate:") for f in g(dup[0])["flags"])                # one of the twins is the duplicate, the richer stays
assert g(7)["verdict"] != "reject"                                                                  # the one with more printed text is kept
assert g(8)["verdict"] == "reject" and g(8)["flags"] == ["empty"] and g(9)["verdict"] == "check"
assert len(pool.asked) == 5                                                                         # one AI call each for पारदः शुद्धः रसः धातुः(the kept one) सूतः; none for the empty, the duplicate, the cross-reference
st2 = ra.run(kz1, pool, cfg, "shadow", 100, lic, silent)                                            # a second run has nothing new
assert st2 == {"checked": 0}

# auto switched on but the agent has no track record yet: it behaves as shadow
kz2 = Fake(docs); ra.run(kz2, Pool(ANS), dict(cfg, audit_percent=0, min_sample=100), "auto", 100, lic, silent)
assert [x["status"] for x in kz2.docs.values()].count("approved") == 1 and kz2.docs["gdraft-%016x" % 1]["agent"]["mode"] == "shadow"

# with a track record (reviewers agreed on 3 of 3): clear cases are decided by the agent, never a "verify" source, a made-up quote or an AI-only reject
hist = [D(100 + i, f"क{i}x", {"translations": {"en": ["x"]}}, status="approved", agent={"verdict": "ok", "version": 1}, reviewedBy="asha") for i in range(3)]
kz3 = Fake(docs + hist); pool3 = Pool(ANS)
st3 = ra.run(kz3, pool3, dict(cfg, audit_percent=0, min_sample=3, min_agreement=0.95), "auto", 100, lic, silent)
s3 = lambda i: kz3.docs[f"gdraft-{i:016x}"]
assert s3(1)["status"] == "approved" and s3(1)["reviewedBy"].startswith("agent:") and s3(1)["autoDecided"] is True
assert s3(2)["status"] == "pending"                                                                  # source status "verify"
assert s3(3)["status"] == "pending" and s3(9)["status"] == "pending" and s3(5)["status"] == "pending"
assert s3(8)["status"] == "rejected" and s3(8)["rejectReason"].endswith("(agent)")                  # empty junk
assert sum(1 for i in (6, 7) if s3(i)["status"] == "rejected") == 1                                  # the duplicate twin
assert s3(1)["agent"]["mode"] == "auto"

# the spot-check sample stays with a person
kz4 = Fake(docs + hist); ra.run(kz4, Pool(ANS), dict(cfg, audit_percent=100, min_sample=3), "auto", 100, lic, silent)
assert kz4.docs["gdraft-%016x" % 1]["status"] == "pending" and kz4.docs["gdraft-%016x" % 1]["agent"]["audit"] is True

# someone edited the draft while the agent was thinking: nothing is overwritten, the run goes on
kz5 = Fake(docs); kz5.fail_rev = {"gdraft-%016x" % 1}
st5 = ra.run(kz5, Pool(ANS), dict(cfg, audit_percent=0), "shadow", 100, lic, silent)
assert "agent" not in kz5.docs["gdraft-%016x" % 1] and st5["checked"] >= 6

# the AI runs out of quota: what was done is kept, the rest waits for the next run
kz6 = Fake(docs); ra.run(kz6, Pool(dict(ANS, **{"पारदः": ai.Exhausted("no quota")})), cfg, "shadow", 100, lic, silent)
assert "agent" not in kz6.docs["gdraft-%016x" % 1]
# an AI answer that is broken is skipped, the others go on
kz7 = Fake(docs); st7 = ra.run(kz7, Pool(dict(ANS, **{"पारदः": RuntimeError("boom")})), cfg, "shadow", 100, lic, silent)
assert st7["failed"] == 1 and "agent" in kz7.docs["gdraft-%016x" % 2]

# agreement and reset
agree, decided = ra.agreement(Fake(docs + hist + [D(200, "अ1x", {}, status="rejected", agent={"verdict": "ok", "version": 1})]))
assert (agree, decided) == (3, 4)
ra.reset(kz1)
assert not any("agent" in x for x in kz1.docs.values() if x["status"] == "pending")
assert "agreed on 3 of 4 decisions (75%)" in ra.stats_text(Fake(docs + hist + [D(200, "अ1x", {}, status="rejected", agent={"verdict": "ok", "version": 1})]))
print("review agent tests ok")
'''

NEWFILES['.github/workflows/review-agent.yml'] = r'''name: Review agent (checks glossary drafts before a person does)

# Reads the pending glossary drafts, checks each against the printed text it came from and writes its opinion into the draft
# (the review website shows it). Mode "shadow" only writes opinions. "auto" may also approve the clear cases and reject exact
# duplicates and empty junk, but only after it has agreed with your reviewers often enough (see REVIEW-AGENT.md).
# Settings: job/settings.env (REVIEW_AGENT_*). Secrets: GEMINI_API_KEYS, KOSHALAYA_TOKEN (Editor rights).

on:
  schedule:
    - cron: "20 4 * * *"       # UTC (India = +5:30): 09:50 IST. Delete a line to run less often.
    - cron: "20 16 * * *"      # 21:50 IST
  workflow_dispatch:
    inputs:
      mode:
        description: "What to run: settings = REVIEW_AGENT_MODE from job/settings.env"
        type: choice
        options: [settings, shadow, auto, stats, reset]
        default: settings
      limit:
        description: "At most this many drafts in this run (empty = REVIEW_AGENT_MAX_PER_RUN)"
        default: ""

concurrency:
  group: koshalaya-ai          # one AI job at a time, so they never compete for the same API quota
  cancel-in-progress: false

jobs:
  review:
    runs-on: ubuntu-latest
    timeout-minutes: 90
    env:
      GEMINI_API_KEYS: ${{ secrets.GEMINI_API_KEYS }}
      KOSHALAYA_TOKEN: ${{ secrets.KOSHALAYA_TOKEN }}
      KOSHALAYA_PROJECT_ID: ${{ vars.KOSHALAYA_PROJECT_ID || secrets.KOSHALAYA_PROJECT_ID }}
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: pip install requests
      - name: Offline tests
        run: python tests/test_review_agent.py
      - name: Review agent
        env:
          MODE: ${{ inputs.mode || 'settings' }}
          LIMIT: ${{ inputs.limit }}
        run: python job/review_agent.py --mode "$MODE" --limit "${LIMIT:-0}"
'''

NEWFILES['REVIEW-AGENT.md'] = r'''# The review agent

A second reader for the glossary drafts. It works through the "To review" queue before a person does and writes an opinion into every draft;
the review website (Glossary tab) shows it, filters by it, and approves everything it found right with one click.
It never writes a glossary entry, never invents a meaning, and never touches anything that is not a pending `glossaryDraft`.

## What it checks

1. Without AI: the word is a clean Devanagari word; there are meanings; every meaning is in the right script (Hindi in Devanagari, English in Latin ...);
   no OCR debris (digits, stray symbols); no gender on a verb; an exact copy of another draft; an entry that only says "see X".
2. With AI (Gemini, `job/ai.py`): the draft against the **printed text** it was read from. The AI must quote the line that supports the meaning;
   if the quote is not really in the printed text, its confidence is cut. A draft with no printed text can never be more than 85% sure.

Result in `agent`: `ok` (looks right) · `fix` (nearly right, the corrected entry is attached: "Use the agent's fix") · `reject` (unusable: not a word, empty, duplicate)
· `check` (a person must look), with a confidence and short reasons.

An entry that says "see कलोड्यम्" gets `fix` with the meanings of कलोड्यम्, when that entry is already in the glossary or approved.

## Switching it on, step by step

1. Add the settings block to `job/settings.env` (the installer does it) and push. Secrets needed: `GEMINI_API_KEYS`, `KOSHALAYA_TOKEN`.
2. Actions > **Review agent** > Run workflow > mode `shadow`. It checks up to `REVIEW_AGENT_MAX_PER_RUN` drafts per run; the schedule continues.
3. Open the Glossary tab: every checked draft shows the agent's verdict; the chips filter by it.
4. Keep reviewing as before, or approve the "agent looks right" ones with the bulk button after a look at a few. Every decision a person makes is compared with the agent's opinion:
   the line at the top of the Glossary tab shows "agreed on N of M decisions".
5. When the agreement is high and M is large (the settings ask for 95% of 100), you may set `REVIEW_AGENT_MODE=auto`. Until the numbers are there, `auto` runs as `shadow` by itself.
6. In auto mode the agent decides alone only for: clear `ok` drafts with printed text, from cleared sources, outside the spot-check sample (10% of them stay for a person);
   and exact duplicates / empty junk (rejects need no AI). Everything it decided says "decided by the agent" and **Back to "To review"** undoes it.

Sources marked `verify` or `restricted` in `kosha/*.json` are never decided by the agent. The agent approves drafts only; exporting them into the glossary stays a separate step.

## Other modes

`stats` prints the agreement. `reset` removes the agent's opinion from the pending drafts (use it after changing the model or the rules). Rule changes bump `AGENT_VERSION`
in `job/review_agent.py`, which makes the next run check everything again.
'''

APPENDS['job/settings.env'] = ('REVIEW_AGENT_MODE', r'''
# --- Review agent (job/review_agent.py, workflow "Review agent") --------------------------------
# shadow = only writes its opinion into each draft (the review website shows it). auto = ALSO approves the clear cases and rejects
# exact duplicates / empty junk by itself, but only after it agreed with your reviewers on at least REVIEW_AGENT_AUTO_MIN_AGREEMENT of at
# least REVIEW_AGENT_AUTO_MIN_SAMPLE of their decisions. Start with shadow; read REVIEW-AGENT.md before switching.
REVIEW_AGENT_MODE=shadow
# drafts checked per run (each needs one AI request)
REVIEW_AGENT_MAX_PER_RUN=100
# the agent's own confidence an "ok" needs (0-1)
REVIEW_AGENT_MIN_CONFIDENCE=0.9
# models of the review (comma separated). Empty = the GEMINI_MODEL chain. A different model than the one that wrote the drafts is a better second opinion.
REVIEW_AGENT_MODELS=
# auto mode only: which kinds of draft it may decide alone (new, add) and which kosha sources count as cleared.
# "verify" and "restricted" sources, and any kosha not listed in kosha/*.json, are NEVER decided by the agent.
REVIEW_AGENT_AUTO_KINDS=new,add
REVIEW_AGENT_AUTO_SOURCES=public-domain,open,cleared
# auto mode only: this share of the clear drafts always stays for a person (a spot check), the same drafts every run
REVIEW_AGENT_AUDIT_PERCENT=10
# auto mode only: the agent decides alone only when it agreed with the reviewers on at least this share of at least this many decisions
REVIEW_AGENT_AUTO_MIN_AGREEMENT=0.95
REVIEW_AGENT_AUTO_MIN_SAMPLE=100
# a draft without printed text (written from verse contexts) can never be more sure than this
REVIEW_AGENT_NO_SOURCE_CAP=0.85
''')



def find_root(arg):
    cands = [Path(arg)] if arg else [Path.cwd(), Path(__file__).resolve().parent]
    for c in list(cands):
        cands += [d for d in c.iterdir() if d.is_dir() and not d.name.startswith(".")] if c.is_dir() else []
    for c in cands:
        if all((c / m).exists() for m in CONFIG["root_markers"]):
            return c
    sys.exit("Repo not found: run this from " + CONFIG["root_hint"] + ", or pass --root PATH")


def as_bytes(text, like):
    """the file's own line endings are kept when an existing file is replaced"""
    text = text.replace("\r\n", "\n")
    if like is not None and b"\r\n" in like:
        text = text.replace("\n", "\r\n")
    return text.encode("utf-8")


def plan(root):
    out = []
    for rel, text in NEWFILES.items():
        p = root / rel
        old = p.read_bytes() if p.exists() else None
        new = as_bytes(text, old)
        kind = "new" if old is None else "same" if old.replace(b"\r\n", b"\n") == new.replace(b"\r\n", b"\n") else "replace"
        out.append({"rel": rel, "kind": kind, "new": new, "old": old})
    for rel, (marker, text) in APPENDS.items():
        p = root / rel
        old = p.read_bytes() if p.exists() else None
        cur = old.decode("utf-8") if old is not None else ""
        if marker in cur:
            out.append({"rel": rel, "kind": "same", "new": old, "old": old}); continue
        add = text.replace("\r\n", "\n")
        joined = cur + ("" if (not cur or cur.endswith(("\n", "\r\n"))) else "\n") + add
        out.append({"rel": rel, "kind": "append" if old is not None else "new", "new": as_bytes(joined, old), "old": old})
    return out


def backups(root):
    d = root / ".apply-backup" / CONFIG["tag"]
    return sorted([x for x in d.iterdir() if x.is_dir()], key=lambda x: x.name) if d.is_dir() else []


def apply(root, dry, test):
    acts = plan(root)
    for a in acts:
        print(f"  {({'new': '+ new file', 'replace': '~ replaced (old copy backed up)', 'append': '+ appended to', 'same': '= already up to date'})[a['kind']]:<32} {a['rel']}")
    todo = [a for a in acts if a["kind"] != "same"]
    if not todo:
        print("\nNothing to do: everything is already in place."); return 0
    if dry:
        print(f"\nDry run: {len(todo)} file(s) would change. Run again without --dry-run to apply."); return 0
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    bdir = root / ".apply-backup" / CONFIG["tag"] / stamp
    manifest = []
    for a in todo:
        p = root / a["rel"]
        if a["old"] is not None:
            (bdir / "files" / a["rel"]).parent.mkdir(parents=True, exist_ok=True)
            (bdir / "files" / a["rel"]).write_bytes(a["old"])
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(a["new"])
        manifest.append({"rel": a["rel"], "action": "created" if a["old"] is None else "changed", "sha_after": sha(a["new"])})
    (bdir / "manifest.json").write_text(json.dumps({"files": manifest}, indent=1), encoding="utf-8")
    gi = root / ".gitignore"
    cur = gi.read_text(encoding="utf-8") if gi.exists() else ""
    if ".apply-backup" not in cur:
        with open(gi, "a", encoding="utf-8", newline="") as f:
            f.write(("" if cur.endswith("\n") or not cur else "\n") + ".apply-backup/\n")
    print(f"\nChanged {len(todo)} file(s). Backup: {bdir.relative_to(root)}   (undo: python {Path(sys.argv[0]).name} --undo)")
    ok = True
    if test:
        for t in CONFIG["tests"]:
            exe = t["cmd"][0]
            if exe != sys.executable and shutil.which(exe) is None:
                print(f"  skipped (not installed: {exe}): {' '.join(t['cmd'])}"); continue
            r = subprocess.run(t["cmd"], cwd=root / t["cwd"], capture_output=True, text=True, encoding="utf-8", errors="replace")
            print(f"  {'tests ok' if r.returncode == 0 else 'TEST FAILED'}: {' '.join(t['cmd'][1:] if exe == sys.executable else t['cmd'])}")
            if r.returncode:
                ok = False; print((r.stdout + r.stderr)[-1500:])
    print("\nNEXT:")
    for line in CONFIG["next"](sorted(a["rel"] for a in todo)):
        print("  " + line)
    return 0 if ok else 1


def undo(root, stamp, dry, force):
    bl = [b for b in backups(root) if (b / "manifest.json").exists()]
    if stamp:
        bl = [b for b in bl if b.name == stamp]
    if not bl:
        print("No backup to undo" + (f" named {stamp}" if stamp else "") + " (see --list)."); return 1
    b = bl[-1]
    files = json.loads((b / "manifest.json").read_text(encoding="utf-8"))["files"]
    print(f"Undo of {b.name}:")
    skipped = 0
    for f in reversed(files):
        p = root / f["rel"]
        cur = p.read_bytes() if p.exists() else None
        edited = cur is not None and sha(cur) != f["sha_after"]
        if cur is None and f["action"] == "created":
            print(f"  = already gone                {f['rel']}"); continue
        if f["action"] != "created" and cur == (b / "files" / f["rel"]).read_bytes():
            print(f"  = already restored            {f['rel']}"); continue          # a first, partly refused undo did this one
        if edited and not force:
            print(f"  ! edited after the run, left as it is (use --force)   {f['rel']}"); skipped += 1; continue
        what = "deleted (it was created by the run)" if f["action"] == "created" else "restored to the old version"
        print(f"  {'would be ' if dry else ''}{what:<36} {f['rel']}")
        if dry:
            continue
        if edited:                                           # --force: keep what the person had, next to the backup
            (b / "edited-before-undo" / f["rel"]).parent.mkdir(parents=True, exist_ok=True)
            (b / "edited-before-undo" / f["rel"]).write_bytes(cur)
        if f["action"] == "created":
            p.unlink(missing_ok=True)
            for parent in p.parents:
                if parent == root or any(parent.iterdir()):
                    break
                parent.rmdir()
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes((b / "files" / f["rel"]).read_bytes())
    if dry:
        print("\nDry run: nothing was changed."); return 0
    if not skipped:
        (b / "manifest.json").rename(b / "manifest.undone.json")
        print("\nUndone. Review with `git status`.")
    else:
        print(f"\n{skipped} file(s) were left as they are: nothing is marked as undone. Use --force to take those back too.")
    return 0 if not skipped else 1


def main():
    ap = argparse.ArgumentParser(description="install the glossary review agent in the Koshalaya repo")
    ap.add_argument("--root"); ap.add_argument("--dry-run", action="store_true"); ap.add_argument("--test", action="store_true")
    ap.add_argument("--list", action="store_true"); ap.add_argument("--force", action="store_true")
    ap.add_argument("--undo", nargs="?", const="", default=None, metavar="BACKUP")
    a = ap.parse_args()
    root = find_root(a.root)
    print(f"Repo: {root}\n")
    if a.list:
        bl = backups(root)
        for b in bl:
            m = (b / "manifest.json").exists()
            print(f"  {b.name}  {'active' if m else 'undone'}  ({sum(1 for x in (b / 'files').rglob('*') if x.is_file()) if (b / 'files').exists() else 0} old file(s) kept)")
        if not bl:
            print("  no backups yet")
        return 0
    if a.undo is not None:
        return undo(root, a.undo, a.dry_run, a.force)
    return apply(root, a.dry_run, a.test)


if __name__ == "__main__":
    sys.exit(main())
