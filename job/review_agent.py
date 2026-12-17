#!/usr/bin/env python3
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
Meanings are short lists (at most 6 per language, each at most 90 characters). Use only these languages: {langs}.
If the part of speech is a noun and the gender is "(none)", also give `fixed.linga` (masculine, feminine, neuter or any) when the printed grammar mark (पु. / स्त्री. / न. / त्रि.) shows it, or when the ending of the word makes it certain; otherwise leave linga empty. Never guess."""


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
        extra = {}
        if f.get("pos") in kz.POS:
            extra["pos"] = f["pos"]
        if f.get("linga") in kz.LINGA + [""]:
            extra["linga"] = f["linga"]
        if tr or extra.get("linga"):                         # a gender-only fix is a real fix too
            fixed = dict({"translations": tr}, **extra)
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
        if fixed and not fixed.get("translations"):          # gender-only fix: keep the meanings the draft already has
            fixed = dict(fixed, translations=meanings_of(d.get("entry")))
        if v == "ok" and fixed:                              # an "ok" with a different entry is a fix
            e0 = d.get("entry") or {}
            same_tr = {k: [x.lower() for x in vals] for k, vals in fixed["translations"].items()} == {k: [x.lower() for x in vals] for k, vals in meanings_of(e0).items()}
            same_meta = fixed.get("linga") in (None, e0.get("linga") or "") and fixed.get("pos") in (None, e0.get("pos"))
            v, fixed = ("ok", None) if (same_tr and same_meta) else ("fix", fixed)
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
def switched_off(kosh):
    """True while a reviewer has paused the agent on the website (document glossAgentSwitch). Never raises."""
    try:
        return kosh.query('*[_id == "glossAgentSwitch"][0].paused') is True
    except Exception:
        return False


def run(kosh, pool, cfg, mode, limit, lic=None, log=log):
    lic = lic if lic is not None else licences()
    cfg = dict(cfg, mode=mode)
    if switched_off(kosh):
        log("review agent: paused on the website (Glossary tab); nothing is checked in this run")
        return {"checked": 0}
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
    for i, d in enumerate(batch):
        if i and i % 10 == 0 and switched_off(kosh):
            log("review agent: paused on the website; the rest waits")
            break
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
