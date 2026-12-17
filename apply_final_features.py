#!/usr/bin/env python3
"""
apply_final_features.py  -  third patch. Run it AFTER apply_pause_gender.py and apply_more_features.py.

Adds the items that were left out before:

  1. Edit the headword of a draft ("edit word" on the card). Only drafts of kind "new" (a word the glossary
     does not have yet); drafts that add to an existing term cannot be renamed, they are linked by id.
  2. Compare meanings: on a draft that has duplicates, "Compare meanings here" lists every version
     (glossary, other drafts) with its meanings and a button to copy them.
  3. Pause / resume the review agent from the Glossary tab (a switch document in Koshalaya; the agent
     checks it at the start of a run and every 10 drafts).
  4. Edit a book's settings after it was added (how one entry looks, work code, language and reference
     abbreviations) and, optionally, read a page range again with the new settings. The drafts of those
     pages that are still in "To review" are replaced; approved / rejected ones stay.
  5. Quota counter: "AI pages read today (UTC)" next to "My koshas" (counts the kosha importer only;
     the review agent and the daily glossary job use the same Gemini quota but are not counted).

Files touched
  SITE:  review-app/functions/api/gloss/[[path]].js, review-app/functions/api/kosha/[[path]].js,
         review-app/src/GlossaryReview.jsx, review-app/src/AddKosha.jsx
  KOSHA: job/kosha_pages.py, job/review_agent.py

USAGE
  python apply_final_features.py --site C:\\path\\samhitalay-automation --kosha C:\\path\\koshalaya-automation --dry
  python apply_final_features.py --site ... --kosha ...             (apply; backups: <repo>/.final_backup/<time>/)
  python apply_final_features.py --site ... --kosha ... --undo      (restore the last backup of THIS script)
  python apply_final_features.py --site ... --kosha ... --undo --dry
  Either --site or --kosha may be left out. Running twice is safe. All-or-nothing per repo.
"""
import argparse, difflib, json, shutil, sys, time
from pathlib import Path

BACKUP_DIR = ".final_backup"
SITE, KOSHA = {}, {}
SITE_REQUIRES = {
    "review-app/functions/api/gloss/[[path]].js": "NOGENDER",
    "review-app/functions/api/kosha/[[path]].js": "/api/kosha/priority",
    "review-app/src/GlossaryReview.jsx": "guessLinga",
    "review-app/src/AddKosha.jsx": "setPriority",
}
KOSHA_REQUIRES = {"job/kosha_pages.py": "_notify", "job/review_agent.py": "def run(kosh, pool"}

# ==================================================================================================
# SITE: gloss API  (rename a word, agent switch)
# ==================================================================================================
SITE["review-app/functions/api/gloss/[[path]].js"] = [
    (r"""      if (b.action === 'expert' || b.action === 'unexpert') {""",
     r"""      if (b.action === 'rename') {                                               // correct the headword of a draft that is still in To review
        const x = await query(env, '*[_id == $id][0]{_id, _rev, status, kind, lemma, lemmaEdited}', {id: b.id})
        if (!x) return json({error: 'Draft not found'}, 404)
        if (x.status !== 'pending') return json({error: 'Only a draft in To review can get a new word.'}, 409)
        if (x.kind === 'add') return json({error: 'This draft adds to an existing term; its word cannot be changed here.'}, 409)
        const w = dev(b.lemma)
        if (!w || w.length > 60) return json({error: 'Type the word in Devanagari.'}, 400)
        if (w === x.lemma) return json({ok: true, lemma: w})
        await mutate(env, [{patch: {id: x._id, ifRevisionID: x._rev, set: {lemma: w, lemmaEdited: x.lemmaEdited || x.lemma, editedBy: data.reviewer}, unset: ['lemmaRoman']}}])
        return json({ok: true, lemma: w})
      }
      if (b.action === 'expert' || b.action === 'unexpert') {"""),
    (r"""    if (request.method === 'GET' && path === '/api/gloss/preexport') {""",
     r"""    if (path === '/api/gloss/agent-switch') {                                  // pause / resume the review agent (the agent reads this document)
      if (request.method === 'POST') {
        const b = await request.json().catch(() => ({}))
        await mutate(env, [{createOrReplace: {_id: 'glossAgentSwitch', _type: 'glossAgentSwitch', paused: !!b.paused, by: data.reviewer || '', at: new Date().toISOString()}}])
        return json({ok: true, paused: !!b.paused})
      }
      const r = await query(env, '*[_id == "glossAgentSwitch"][0]{paused, by, at}')
      return json({paused: !!(r && r.paused), by: (r && r.by) || '', at: (r && r.at) || ''})
    }
    if (request.method === 'GET' && path === '/api/gloss/preexport') {"""),
]

# ==================================================================================================
# SITE: kosha API (settings, quota)
# ==================================================================================================
SITE["review-app/functions/api/kosha/[[path]].js"] = [
    (r"""lastRunUrl, quotaHitAt, priority,""",
     r"""lastRunUrl, quotaHitAt, priority, workCode, layout, "langAbbr": langAbbr[]{label, lang}, "refAbbr": refAbbr[]{label, meaning},"""),
    (r"""    if (path === '/api/kosha/priority') {""",
     r"""    if (path === '/api/kosha/settings') {                                  // change how a book is read; optionally read some pages again
      const slug = clean(b.slug, 80)
      const d = await query(env, '*[_type == "koshaJob" && slug == $s][0]{_id, status, pdfFirst, pdfLast}', {s: slug})
      if (!d) return json({error: 'Kosha not found'}, 404)
      if (d.status === 'reading' || d.status === 'queued') return json({error: 'Pause the book first, then change its settings.'}, 409)
      const set = {workCode: clean(b.workCode, 20).toUpperCase(), layout: clean(b.layout, 600),
                   langAbbr: pairs(b.langAbbr, 'lang').filter((x) => LANG_RE.test(x.lang)), refAbbr: pairs(b.refAbbr, 'meaning'), updatedAt: new Date().toISOString()}
      const from = parseInt(b.rereadFrom, 10) || 0, to = parseInt(b.rereadTo, 10) || 0
      if (from || to) {
        if (!(from > 0 && to >= from) || to - from > 2000) return json({error: 'To read pages again give both a first and a last page (PDF page numbers, first <= last), or leave both empty.'}, 400)
        if (d.pdfFirst && (from < d.pdfFirst || (d.pdfLast && to > d.pdfLast))) return json({error: `This book is read from page ${d.pdfFirst} to ${d.pdfLast}.`}, 400)
        Object.assign(set, {rereadFrom: from, rereadTo: to, status: 'queued', message: `Waiting to read pages ${from}-${to} again`})
      }
      await mutate(env, [{patch: {id: d._id, set}}])
      if (from) await dispatch(env, {job: slug})
      return json({ok: true})
    }
    if (path === '/api/kosha/priority') {"""),
    (r"""    if (request.method === 'GET' && path === '/api/kosha/runs') {""",
     r"""    if (request.method === 'GET' && path === '/api/kosha/quota') {          // pages the importer sent to the AI today (UTC)
      const r = await query(env, '*[_id == "koshaQuotaDay"][0]{day, pages}')
      const today = new Date().toISOString().slice(0, 10)
      return json({day: today, pages: r && r.day === today ? r.pages : 0})
    }
    if (request.method === 'GET' && path === '/api/kosha/runs') {"""),
]

# ==================================================================================================
# SITE: AddKosha.jsx
# ==================================================================================================
SITE["review-app/src/AddKosha.jsx"] = [
    (r"""  const [err, setErr] = useState('')
""",
     r"""  const [err, setErr] = useState('')
  const [ed, setEd] = useState(null)               // the book whose settings are being edited
  const [quota, setQuota] = useState(null)         // AI pages read today
"""),
    (r"""  const setPriority = async""",
     r"""  const openEdit = (j) => setEd({slug: j.slug, workCode: j.workCode || '', layout: j.layout || '',
    langAbbr: (j.langAbbr || []).map((x) => `${x.label} = ${x.lang}`).join('\n'), refAbbr: (j.refAbbr || []).map((x) => `${x.label} = ${x.meaning}`).join('\n'), from: '', to: ''})
  const saveSettings = async () => {
    if (!ed) return
    if ((ed.from || ed.to) && !window.confirm(`Read pages ${ed.from}-${ed.to} again? Their drafts still in “To review” are replaced; approved and rejected drafts stay.`)) return
    try { await post('/api/kosha/settings', {slug: ed.slug, workCode: ed.workCode, layout: ed.layout, langAbbr: ed.langAbbr, refAbbr: ed.refAbbr, rereadFrom: ed.from, rereadTo: ed.to}); setEd(null); setTimeout(load, 3000) } catch (x) { setErr(x.message) }
  }
  const setPriority = async"""),
    (r"""    api('/api/kosha/runs').then((r) => setRuns(r.runs || [])).catch(() => {})""",
     r"""    api('/api/kosha/runs').then((r) => setRuns(r.runs || [])).catch(() => {})
    api('/api/kosha/quota').then(setQuota).catch(() => {})"""),
    (r"""onClick={() => retry(j.slug)}>Re-read {(j.skippedPages || []).length} skipped pages</button>}""",
     r"""onClick={() => retry(j.slug)}>Re-read {(j.skippedPages || []).length} skipped pages</button>}{' '}
            {['paused', 'stopped', 'drafts_ready', 'error'].includes(j.status) && <button type="button" className="alt" onClick={() => openEdit(j)}>⚙ Settings</button>}
            {ed && ed.slug === j.slug && (
              <div style={{background: '#faf6ee', padding: 8, borderRadius: 6, marginTop: 6}}>
                <small>How one entry looks</small>
                <textarea rows={3} value={ed.layout} onChange={(e) => setEd({...ed, layout: e.target.value})} />
                <small>Work code</small> <input value={ed.workCode} onChange={(e) => setEd({...ed, workCode: e.target.value})} style={{width: 90}} />
                <br /><small>Language abbreviations (one per line: abbreviation = language code)</small>
                <textarea rows={3} value={ed.langAbbr} onChange={(e) => setEd({...ed, langAbbr: e.target.value})} />
                <small>Reference abbreviations (abbreviation = meaning)</small>
                <textarea rows={3} value={ed.refAbbr} onChange={(e) => setEd({...ed, refAbbr: e.target.value})} />
                <small>Read pages again with these settings (PDF page numbers; leave empty to only save):</small>{' '}
                <input value={ed.from} onChange={(e) => setEd({...ed, from: e.target.value})} placeholder="from" style={{width: 70}} /> – <input value={ed.to} onChange={(e) => setEd({...ed, to: e.target.value})} placeholder="to" style={{width: 70}} />
                <br /><button type="button" onClick={saveSettings}>Save</button>{' '}<button type="button" className="alt" onClick={() => setEd(null)}>Cancel</button>
              </div>
            )}"""),
    (r"""<b>My koshas</b>""",
     r"""<b>My koshas</b>{quota && <small className="muted"> · AI pages read today (UTC): {quota.pages}</small>}"""),
]

# ==================================================================================================
# SITE: GlossaryReview.jsx
# ==================================================================================================
SITE["review-app/src/GlossaryReview.jsx"] = [
    (r"""  const flagExpert = async () =>""",
     r"""  const [lemmaShown, setLemmaShown] = useState(d.lemma)
  const renameWord = async () => {
    const w = window.prompt('Correct the word (Devanagari). Only new terms can be changed.', lemmaShown)
    if (!w || w.trim() === lemmaShown) return
    try { const r = await post('/api/gloss/decide', {id: d._id, action: 'rename', lemma: w.trim()}); setLemmaShown(r.lemma || lemmaShown); setInfo('Word changed. The agent’s earlier check was for the old spelling.') } catch (x) { setErr(x.message) }
  }
  const flagExpert = async () =>"""),
    (r"""<b style={{fontSize: '1.3em'}}>{d.lemma}</b>""",
     r"""<b style={{fontSize: '1.3em'}}>{lemmaShown}</b>{editable && d.kind !== 'add' && <> <a href="#" onClick={(x) => { x.preventDefault(); renameWord() }}>✎ edit word</a></>}"""),
    (r"""Show them together</a>""",
     r"""Show them together</a> · <a href="#" onClick={(x) => { x.preventDefault(); setOpen(open === d.lemma ? '' : d.lemma) }}>Compare meanings here</a>"""),
    (r"""      <AgentBox d={d} editable={editable} onUseFix={useFix} />""",
     r"""      {open === d.lemma && <Target target={d.lemma} api={api} canCopy={editable} onFind={onFind} onCopy={(r) => { setTr((t) => mergeTranslations(t, r.translations)); setInfo('Meanings copied from the other version. Check them, then approve.') }} />}
      <AgentBox d={d} editable={editable} onUseFix={useFix} />"""),
    (r"""const [prog, setProg] = useState(null)""",
     r"""const [prog, setProg] = useState(null)
  const [agentOff, setAgentOff] = useState(false)   // the review agent is paused"""),
    (r"""  const showProgress = () =>""",
     r"""  useEffect(() => { api('/api/gloss/agent-switch').then((r) => setAgentOff(!!r.paused)).catch(() => {}) }, [])
  const toggleAgent = async () => {
    const next = !agentOff
    if (next && !window.confirm('Pause the review agent? It will not check new drafts until you resume it.')) return
    try { await post('/api/gloss/agent-switch', {paused: next}); setAgentOff(next) } catch (x) { setMsg(x.message) }
  }
  const showProgress = () =>"""),
    (r"""<button className="alt" onClick={showProgress}>Progress</button>""",
     r"""<button className="alt" onClick={showProgress}>Progress</button>{' '}
          <button className="alt" onClick={toggleAgent}>{agentOff ? '▶ Resume the review agent' : '⏸ Pause the review agent'}</button>{agentOff && <small className="muted"> the agent is paused</small>}"""),
]

# ==================================================================================================
# KOSHA repo
# ==================================================================================================
KOSHA["job/kosha_pages.py"] = [
    (r"""def _notify(text):""",
     r'''def _count_ai(kosh, n):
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


def _notify(text):'''),
    (r"""def _retry_skipped(prof, kosh, st, first, last):""",
     r'''ST_FIELDS = "{nextPage, carry, skippedPages, draftsNew, draftsAdd, mainHead, retryPages, rereadFrom, rereadTo}"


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


def _retry_skipped(prof, kosh, st, first, last):'''),
    (r"""{nextPage, carry, skippedPages, draftsNew, draftsAdd, mainHead, retryPages}""",
     r"""{nextPage, carry, skippedPages, draftsNew, draftsAdd, mainHead, retryPages, rereadFrom, rereadTo}"""),
    (r"""    if st.get("retryPages"):""",
     r"""    if st.get("rereadFrom"):                               # "Read pages again" was pressed in the settings of this book
        st = _prepare_reread(prof, kosh, st, first, last)
    if st.get("retryPages"):"""),
    (r"""    halt = ""
    while n <= last and not stopped:""",
     r"""    halt = ""
    counted = 0
    while n <= last and not stopped:"""),
    (r"""        n = done_to + 1
""",
     r"""        _count_ai(kosh, ai_used - counted)
        counted = ai_used
        n = done_to + 1
"""),
]

KOSHA["job/review_agent.py"] = [
    (r"""def run(kosh, pool, cfg, mode, limit, lic=None, log=log):""",
     r'''def switched_off(kosh):
    """True while a reviewer has paused the agent on the website (document glossAgentSwitch). Never raises."""
    try:
        return kosh.query('*[_id == "glossAgentSwitch"][0].paused') is True
    except Exception:
        return False


def run(kosh, pool, cfg, mode, limit, lic=None, log=log):'''),
    (r"""    cfg = dict(cfg, mode=mode)
    batch = pending_batch(kosh, limit or cfg["max_per_run"])""",
     r"""    cfg = dict(cfg, mode=mode)
    if switched_off(kosh):
        log("review agent: paused on the website (Glossary tab); nothing is checked in this run")
        return {"checked": 0}
    batch = pending_batch(kosh, limit or cfg["max_per_run"])"""),
    (r"""    for d in batch:
        fp = fingerprint(d)""",
     r"""    for i, d in enumerate(batch):
        if i and i % 10 == 0 and switched_off(kosh):
            log("review agent: paused on the website; the rest waits")
            break
        fp = fingerprint(d)"""),
]

# ==================================================================================================
# machinery
# ==================================================================================================
def read(p):
    return p.read_bytes().decode("utf-8")


def write(p, s):
    p.write_bytes(s.encode("utf-8"))


def plan_repo(root, edits, requires):
    changes, problems = [], []
    for rel, pairs in edits.items():
        p = root / rel
        if not p.exists():
            problems.append(f"missing file: {rel}")
            continue
        text = read(p)
        nl = "\r\n" if "\r\n" in text else "\n"
        cur = text.replace("\r\n", "\n")
        need = requires.get(rel)
        todo = done = 0
        if need and need not in cur and not all(cur.count(n) >= 1 for _, n in pairs):
            problems.append(f"{rel}: run apply_pause_gender.py first (expected {need!r} in it)")
            continue
        for old, new in pairs:
            n_old, n_new = cur.count(old), cur.count(new)
            if n_new >= 1:                                     # the new text is already there
                done += 1
            elif n_old == 1:
                cur = cur.replace(old, new)
                todo += 1
            else:
                problems.append(f"{rel}: expected text found {n_old}x (need exactly 1): {old.strip().splitlines()[0][:70]!r}")
        if todo:
            changes.append((rel, text, cur.replace("\n", nl)))
        elif done and not todo:
            print(f"  already applied: {rel}")
    return changes, problems


def show_diff(rel, a, b):
    print("\n".join(difflib.unified_diff(a.splitlines(), b.splitlines(), f"a/{rel}", f"b/{rel}", lineterm="", n=2)))


def do_apply(root, edits, requires, dry, label):
    print(f"\n== {label}: {root}")
    changes, problems = plan_repo(root, edits, requires)
    if problems:
        print("  PROBLEMS, nothing written in this repo:")
        for x in problems:
            print("   -", x)
        return False
    if not changes:
        print("  nothing to do")
        return True
    for rel, a, b in changes:
        print(f"  {'would change' if dry else 'changing'}: {rel}")
        if dry:
            show_diff(rel, a, b)
    if dry:
        return True
    bdir = root / BACKUP_DIR / time.strftime("%Y%m%d-%H%M%S")
    for rel, a, b in changes:
        dst = bdir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / rel, dst)
    (bdir / "manifest.json").write_text(json.dumps({"files": [c[0] for c in changes]}, indent=1), encoding="utf-8")
    for rel, a, b in changes:
        write(root / rel, b)
    print(f"  done. Backup: {bdir}   (undo with --undo)")
    return True


def do_undo(root, edits, requires, dry, label):
    print(f"\n== {label} (undo): {root}")
    base = root / BACKUP_DIR
    runs = sorted([d for d in base.iterdir() if (d / "manifest.json").exists()]) if base.exists() else []
    if not runs:
        print("  no backup found, nothing to undo")
        return True
    last = runs[-1]
    for rel in json.loads((last / "manifest.json").read_text(encoding="utf-8"))["files"]:
        src, dst = last / rel, root / rel
        if not src.exists():
            print(f"  backup file missing: {rel}")
            continue
        if dry:
            print(f"  would restore: {rel}")
            if dst.exists():
                show_diff(rel, read(dst), read(src))
        else:
            shutil.copy2(src, dst)
            print(f"  restored: {rel}")
    if not dry:
        shutil.move(str(last), str(last) + ".undone")
        print(f"  backup folder renamed to {last.name}.undone")
    return True


def main():
    ap = argparse.ArgumentParser(description="Third patch: rename word, compare, agent switch, book settings, quota counter (patch, dry-run, undo)")
    ap.add_argument("--site", help="folder of the samhitalay-automation repo (contains review-app/)")
    ap.add_argument("--kosha", help="folder of the koshalaya-automation repo (contains job/kosha_pages.py)")
    ap.add_argument("--dry", action="store_true", help="show what would happen, write nothing")
    ap.add_argument("--undo", action="store_true", help="restore the files from the last backup of this script")
    a = ap.parse_args()
    if not (a.site or a.kosha):
        ap.error("give --site and/or --kosha")
    fn = do_undo if a.undo else do_apply
    ok = True
    if a.site:
        ok &= fn(Path(a.site), SITE, SITE_REQUIRES, a.dry, "SITE")
    if a.kosha:
        ok &= fn(Path(a.kosha), KOSHA, KOSHA_REQUIRES, a.dry, "KOSHA")
    if a.dry:
        print("\n(dry run: nothing was written)")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
