#!/usr/bin/env python3
"""Koshalaya automation: draft missing glossary entries, link words, export approved drafts.

  --mode auto      relink, then draft          (what the schedule runs)
  --mode relink    fill the empty entryId of chapterWords words for lemmas Koshalaya has now (no AI)
  --mode draft     lemmas used in verses but missing in Koshalaya, most used first -> AI writes a DRAFT entry each -> glossaryDraft documents
  --mode status    how many drafts are pending / approved / rejected / exported
  --mode export    approved drafts -> glossary_patch_<date>.json for `python sanskrit_glossary.py patch FILE` (add --mark-exported afterwards)

Where the used words come from: Koshalaya's own `chapterWords` (verse -> words, built from DCS) and, if SAMHITALAY_PROJECT_ID is set, the
`words[]` of your Samhitalaya chapters. Reviewers approve drafts on the review website. Nothing is written into the glossary pages here.
Settings: job/settings.env (GLOSS_*).
"""
import argparse
import json
import re
import sys
from collections import Counter
from datetime import datetime, timezone

import ai
import koshalaya as kz
from koshalaya import E, log

SYSTEM = (
    "You are a careful Sanskrit lexicographer helping an Ayurveda glossary. You STRUCTURE what is known; you never invent. "
    "If you are not sure of a field, leave it empty ('' or []) and lower the confidence. Prefer the sense used in Ayurvedic "
    "and Sanskrit scientific texts (Caraka, Susruta, Vagbhata, Amarakosha) and give that sense first. Reply with JSON only.")

UNLINKED = '(!defined(entryId) || entryId == "") && defined(lemma) && lemma != "" && pos != "PUNCT"'


# ------------------------------------------------------------------ which words are missing
def used_from_chapterwords(kosh, cnt, pos, ctx):
    ids = kosh.query('*[_type == "chapterWords"]._id') or []
    for i in range(0, len(ids), 5):
        for d in kosh.query('*[_id in $ids]{"v": verses[count(words[' + UNLINKED + ']) > 0]{shlokaId, "f": words[].form, "w": words[' + UNLINKED
                            + ']{lemma, pos}}}', {"ids": ids[i:i + 5]}) or []:
            for v in d.get("v") or []:
                for w in v.get("w") or []:
                    add(cnt, pos, ctx, w, v.get("shlokaId") or "", " ".join(x for x in (v.get("f") or []) if x)[:200])


def used_from_samhitalay(sam, cnt, pos, ctx):
    q = ('coalesce(%s[count(words[!defined(entryId) && defined(lemma) && lemma != ""]) > 0]{citation, mula, '
         '"w": words[!defined(entryId) && defined(lemma) && lemma != ""]{lemma, pos}}, [])')
    ids = sam.query('*[_type == "chapter" && !(_id in path("drafts.**"))]._id') or []
    for i in range(0, len(ids), 20):
        for ch in sam.query('*[_id in $ids]{title, "u": ' + q % "verses" + " + " + q % "groups" + "}", {"ids": ids[i:i + 20]}) or []:
            for u in ch.get("u") or []:
                for w in u.get("w") or []:
                    add(cnt, pos, ctx, w, f"{ch.get('title') or ''} {u.get('citation') or ''}".strip(), " ".join(str(u.get("mula") or "").split())[:200])


def add(cnt, pos, ctx, w, cite, text):
    lem = kz.nfc(w.get("lemma"))
    if not lem or kz.norm(lem) != lem or len(lem) > 40:
        return
    cnt[lem] += 1
    pos.setdefault(lem, Counter())[kz.UPOS2POS.get(w.get("pos") or "", w.get("pos") or "")] += 1
    c = ctx.setdefault(lem, [])
    if len(c) < 3 and text and all(x["cite"] != cite for x in c):
        c.append({"cite": cite, "text": text})


def used_lemmas(kosh):
    cnt, pos, ctx = Counter(), {}, {}
    used_from_chapterwords(kosh, cnt, pos, ctx)
    sam = kz.samhitalay()
    if sam.enabled:
        used_from_samhitalay(sam, cnt, pos, ctx)
    return {l: {"count": n, "pos": pos[l].most_common(1)[0][0], "contexts": ctx.get(l, [])} for l, n in cnt.items()}


# ------------------------------------------------------------------ AI draft
def prompt_for(items, langs):
    payload = [{"lemma": l, "pos_hint": i["pos"], "times_used": i["count"], "example_verses": [c["text"] for c in i["contexts"]]} for l, i in items]
    names = ", ".join(f"{k} = {kz.LANG_NAMES.get(k, k)}" for k in langs)
    return (
        "Write one glossary entry for each lemma below.\n\nINPUT:\n" + json.dumps(payload, ensure_ascii=False, indent=1) + "\n\n"
        "OUTPUT: ONE JSON object {\"entries\": [ENTRY, ...]} with exactly one ENTRY per input lemma; `lemma` copied letter for letter. ENTRY keys:\n"
        "  lemma, pos (one of: " + ", ".join(kz.POS) + "),\n"
        "  linga (masculine|feminine|neuter|any, or '' when not a noun/adjective), anta (e.g. akaranta, or ''),\n"
        "  dhatu: [{root (Devanagari), gana ('1'-'10' or ''), pada (parasmaipada|atmanepada|ubhayapada|''), pratyaya, artha}],\n"
        "  vyutpatti: one short Sanskrit derivation line or '',\n"
        "  senses: [{artha (short Sanskrit gloss), domain (ayurveda|general|grammar|philosophy|...), translations: {lang: [meanings]}}],\n"
        "  translations: {lang: [meanings]},  ayurveda_note: one line or '',  confidence: high|medium|low.\n"
        f"Translation languages: {names}. 1-4 short meanings per language; use [] for a language you cannot do reliably.\n"
        "Rules: at most 4 senses; for verb roots use pos 'dhatu' or 'verb' and put the root in dhatu; proper names -> pos 'noun' and say "
        "it is a name in the first sense; the example verses are the words of a verse (unsandhied) and only show how the word is used.")


def clean(raw, lemma, langs):
    if not isinstance(raw, dict) or kz.nfc(raw.get("lemma")) != lemma:
        return None

    def trs(d):
        out = {}
        if isinstance(d, dict):
            for lg in langs:
                v = kz.strlist(d.get(lg))
                if v:
                    out[lg] = v
        return out

    senses = []
    for s in (raw.get("senses") or [])[:4]:
        if isinstance(s, dict):
            artha = " ".join(str(s.get("artha") or "").split())[:160]
            dom = re.sub(r"[^a-z_\- ]", "", str(s.get("domain") or "").lower())[:30].strip()
            tr = trs(s.get("translations"))
            if artha or tr:
                senses.append({k: v for k, v in (("artha", artha), ("domain", dom), ("translations", tr)) if v})
    etr = trs(raw.get("translations"))
    if not senses and not etr:
        return None
    dhatu = []
    for d in (raw.get("dhatu") or [])[:3]:
        if isinstance(d, dict) and str(d.get("root") or "").strip():
            dhatu.append({"root": kz.nfc(d["root"]), "gana": str(d.get("gana") or "").strip()[:3], "pada": str(d.get("pada") or "").strip()[:20],
                          "pratyaya": str(d.get("pratyaya") or "").strip()[:40], "artha": str(d.get("artha") or "").strip()[:160]})
    pos = str(raw.get("pos") or "").strip().lower()
    linga = str(raw.get("linga") or "").strip().lower()
    cf = str(raw.get("confidence") or "low").strip().lower()
    note = "Auto-written draft; confidence " + (cf if cf in ("high", "medium", "low") else "low") + "."
    ay = " ".join(str(raw.get("ayurveda_note") or "").split())[:300]
    if ay:
        note += " Ayurveda note: " + ay
    entry = {"pos": pos if pos in kz.POS else "other", "linga": linga if linga in kz.LINGA else "",
             "anta": str(raw.get("anta") or "").strip()[:30], "dhatu": dhatu,
             "vyutpatti": " ".join(str(raw.get("vyutpatti") or "").split())[:300], "senses": senses, "translations": etr, "note": note,
             "tags": ["ai-low-confidence"] if cf not in ("high", "medium") else []}
    return {k: v for k, v in entry.items() if v not in ("", [], {})}


def make_validator(want, langs):
    def validate(data):
        items = data.get("entries") if isinstance(data, dict) else data
        if not isinstance(items, list):
            raise ValueError("no entries list")
        out = {}
        for r in items:
            lem = kz.nfc(r.get("lemma")) if isinstance(r, dict) else ""
            if lem in want:
                e = clean(r, lem, langs)
                if e:
                    out[lem] = e
        if not out:
            raise ValueError("no usable entry in the answer")
        return out
    return validate


def run_draft(a):
    kosh = kz.koshalaya()
    try:
        if kosh.query('*[_id == "glossDailySwitch"][0].paused') is True:
            log("glossary drafts: paused on the website (Glossary tab); nothing is drafted in this run")
            return
    except Exception:
        pass
    langs = [x.strip() for x in E("GLOSS_LANGS", "en,hi,mr,gu").split(",") if x.strip()]
    limit = a.limit or int(E("GLOSS_MAX_LEMMAS_PER_RUN", "120"))
    batch_n = max(1, int(E("GLOSS_BATCH", "8")))
    min_count = int(E("GLOSS_MIN_COUNT", "2"))
    lk = kz.Lookup(kosh)
    lk.probe()
    if not lk.enabled:
        log("Koshalaya lookup is off (check KOSHALAYA_PROJECT_ID / KOSHALAYA_TOKEN); nothing drafted.")
        return
    used = used_lemmas(kosh)
    have = set(kosh.query('*[_type == "glossaryDraft"].lemma') or [])
    have |= set(kosh.query('*[_type == "draftArchive"].lemmas[]') or [])
    rows = sorted(((l, i) for l, i in used.items() if i["count"] >= min_count and l not in have), key=lambda x: -x[1]["count"])
    todo = []
    for i in range(0, len(rows), 100):
        chunk = rows[i:i + 100]
        lk.lookup([l for l, _ in chunk])
        todo += [(l, inf) for l, inf in chunk if not lk.exists(l)]
        if len(todo) >= limit:
            break
    todo = todo[:limit]
    log(f"glossary drafts: {len(rows)} lemmas used >= {min_count}x without a draft; {len(todo)} lack a Koshalaya entry; "
        f"this run writes at most {limit} | languages {langs} | {batch_n} per request")
    if not todo:
        return
    pool = ai.Pool()
    made, now = 0, datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for i in range(0, len(todo), batch_n):
        part = todo[i:i + batch_n]
        try:
            res = pool.ask(SYSTEM, prompt_for(part, langs), validate=make_validator({l for l, _ in part}, langs))
        except ai.Exhausted as e:
            log(f"stopping: {e}. Done so far is saved; the next run continues.")
            break
        except RuntimeError as e:
            log(f"batch skipped ({e}); it stays for the next run")
            continue
        docs = [{"_id": kz.draft_id(l), "_type": kz.DRAFT_TYPE, "kind": "new", "status": "pending", "lemma": l,
                 "lemmaRoman": "", "entry": res[l], "timesUsed": inf["count"], "contexts": inf["contexts"],
                 "source": "auto-draft", "createdAt": now} for l, inf in part if l in res]
        kosh.mutate([{"createIfNotExists": d} for d in docs])
        made += len(docs)
        log(f"{made} drafts written")
    log(f"glossary drafts written this run: {made}")


# ------------------------------------------------------------------ link words (no AI)
def run_relink(a):
    kosh = kz.koshalaya()
    lk = kz.Lookup(kosh)
    lk.probe()
    if not lk.enabled:
        log("Koshalaya lookup is off; nothing linked.")
        return
    ids = kosh.query('*[_type == "chapterWords"]._id') or []
    max_docs = int(E("GLOSS_RELINK_MAX_DOCS", "400"))
    done_docs = linked = 0
    for did in ids:
        if done_docs >= max_docs:
            break
        d = kosh.query('*[_id == $id][0]{_id, _rev, "v": verses[]{_key, "w": words[' + UNLINKED + ']{_key, lemma, pos}}}', {"id": did})
        if not d:
            continue
        lk.lookup([w["lemma"] for v in d.get("v") or [] for w in v.get("w") or []])
        sets = {}
        for v in d.get("v") or []:
            for w in v.get("w") or []:
                eid = lk.resolve(w["lemma"], kz.UPOS2POS.get(w.get("pos") or "", ""))
                if eid:
                    sets[f'verses[_key=="{v["_key"]}"].words[_key=="{w["_key"]}"].entryId'] = eid
        if not sets:
            continue
        keys = list(sets)
        muts = []
        for i in range(0, len(keys), 300):
            p = {"id": d["_id"], "set": {k: sets[k] for k in keys[i:i + 300]}}
            if i == 0:
                p["ifRevisionID"] = d["_rev"]
            muts.append({"patch": p})
        try:
            kosh.mutate(muts)
            linked += len(sets)
            done_docs += 1
        except RuntimeError as e:
            log(f"{did}: not changed ({str(e)[:120]}); it may have been rebuilt meanwhile, the next run retries")
    log(f"relink: {linked} words linked in {done_docs} chapter documents")


# ------------------------------------------------------------------ status / export
def run_status(a):
    c = kz.koshalaya().query('{"pending": count(*[_type == "glossaryDraft" && status == "pending"]), "approved": count(*[_type == "glossaryDraft" && status == "approved"]), '
                             '"rejected": count(*[_type == "glossaryDraft" && status == "rejected"]), "exported": count(*[_type == "glossaryDraft" && status == "exported"])}')
    log("glossary drafts:", ", ".join(f"{k} {v}" for k, v in c.items()))


def run_export(a):
    kosh = kz.koshalaya()
    k = (getattr(a, "kosha", "") or "").strip()      # only the drafts of ONE book (its slug, see the Add kosha tab / Glossary filter)
    rows = kosh.query('*[_type == "glossaryDraft" && status == "approved" && hidden != true%s] | order(lemma asc){_id, kind, lemma, entryId, entry, reviewedBy, reviewedAt}' % (' && kosha == $k' if k else ''), {"k": k} if k else {}) or []
    patches = []
    for r in rows:
        merge = kz.merge_from(r.get("entry"), r.get("kind") or "new", r.get("reviewedBy") or "", (r.get("reviewedAt") or "")[:10])
        if not merge:
            continue
        if r.get("kind") == "add":
            patches.append({"id": r["entryId"], "merge": merge} if r.get("entryId") else {"lemma": r["lemma"], "merge": merge})
        else:
            patches.append({"lemma": r["lemma"], "create_if_missing": True, "merge": merge})
    out = a.out or f"glossary_patch_{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M')}.json"
    if not patches:
        log("no approved drafts to export")
        return
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"patches": patches}, f, ensure_ascii=False, indent=1)
    log(f"{len(patches)} approved drafts written to {out}.  Next:  python sanskrit_glossary.py patch {out} --dry-run")
    if a.mark_exported:
        kosh.mutate([{"patch": {"id": r["_id"], "set": {"status": "exported"}}} for r in rows])
        log("those drafts are now marked exported")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--mode", choices=["auto", "relink", "draft", "status", "export"], default="auto")
    ap.add_argument("--limit", type=int, default=0, help="draft: at most this many lemmas in this run")
    ap.add_argument("--out", default="", help="export: file name")
    ap.add_argument("--mark-exported", action="store_true", help="export: mark the exported drafts as exported")
    ap.add_argument("--kosha", default="", help="export: only the approved drafts of this book (kosha slug)")
    a = ap.parse_args()
    if a.mode in ("auto", "relink"):
        run_relink(a)
    if a.mode in ("auto", "draft"):
        run_draft(a)
    if a.mode == "status":
        run_status(a)
    if a.mode == "export":
        run_export(a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
