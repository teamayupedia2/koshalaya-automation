#!/usr/bin/env python3
"""
apply_last_features.py  -  fourth patch. Run it AFTER apply_pause_gender.py, apply_more_features.py and apply_final_features.py.

Adds the five "what is next" items:

  1. Session summary (Glossary tab): approved / rejected (incl. bulk) / marked "needs expert" today, first decision
     time, drafts still to review. Kept in this browser; "Start a new session" resets it.
  2. Export of the "needs expert" list as a CSV file (opens in Excel; Devanagari is kept).
  3. "Fill gender in approved nouns": fills the gender of approved nouns that have none from the way the word
     ends (-म् neuter, -ा/-ी/-ू feminine, -ः masculine) and marks them "gender guessed" so you can look at them:
       - new quality filter "Gender guessed, to check"
       - a green "it is right" link on such a card (takes the mark away)
       - "Check before export" also counts the ones not yet checked
  4. Review agent: a gender-only fix is now kept (before, a fix without meanings was thrown away), and the prompt asks
     for the gender of nouns that have none (from the printed grammar mark, or the ending when it is sure).
     NOTE: only drafts the agent checks from now on get this. To re-check all pending drafts raise
     AGENT_VERSION in job/review_agent.py (that uses AI quota for every pending draft).
  5. Pause / resume the DAILY glossary job (job/glossary_ai_daily.py) from the Glossary tab, like the review agent.

Files touched
  SITE:  review-app/functions/api/gloss/[[path]].js, review-app/src/GlossaryReview.jsx
  KOSHA: job/review_agent.py, job/glossary_ai_daily.py

USAGE
  python apply_last_features.py --site C:\\path\\samhitalay-automation --kosha C:\\path\\koshalaya-automation --dry
  python apply_last_features.py --site ... --kosha ...             (apply; backups: <repo>/.last_backup/<time>/)
  python apply_last_features.py --site ... --kosha ... --undo      (restore the last backup of THIS script)
  python apply_last_features.py --site ... --kosha ... --undo --dry
  Either --site or --kosha may be left out. Running twice is safe. All-or-nothing per repo.
"""
import argparse, difflib, json, shutil, sys, time
from pathlib import Path

BACKUP_DIR = ".last_backup"
SITE, KOSHA = {}, {}
SITE_REQUIRES = {
    "review-app/functions/api/gloss/[[path]].js": "agent-switch",
    "review-app/src/GlossaryReview.jsx": "toggleAgent",
}
KOSHA_REQUIRES = {"job/review_agent.py": "switched_off", "job/glossary_ai_daily.py": "def run_draft"}

# ==================================================================================================
# SITE: gloss API
# ==================================================================================================
SITE["review-app/functions/api/gloss/[[path]].js"] = [
    # constants + gender guess (same rule as the card)
    (r"""const NOGENDER = '(entry.pos == "noun" && (!defined(entry.linga) || entry.linga == ""))'
""",
     r"""const NOGENDER = '(entry.pos == "noun" && (!defined(entry.linga) || entry.linga == ""))'
const guessLinga = (w) => {                                                // gender from the way the headword ends: only a hint
  const s = String(w || '').replace(/[^\u0900-\u097f]/g, '')
  if (/\u092e\u094d$/.test(s)) return 'neuter'
  if (/[\u093e\u0940\u0942]$/.test(s)) return 'feminine'
  if (/\u0903$/.test(s)) return 'masculine'
  return null
}
"""),
    (r"""autoDecided, approvedVia, expert'""",
     r"""autoDecided, approvedVia, expert, lingaGuessed'"""),
    # quality filter: guessed gender
    (r"""  else if (quality === 'expert') conds.push('expert == true')""",
     r"""  else if (quality === 'expert') conds.push('expert == true')
  else if (quality === 'guessed') conds.push('lingaGuessed == true')"""),
    # approving takes the "guessed" mark away (the reviewer has seen the gender)
    (r"""      if (status === 'pending') { set.autoDecided = false; unset.push('approvedVia', 'rejectReason') }""",
     r"""      if (status === 'pending') { set.autoDecided = false; unset.push('approvedVia', 'rejectReason') }
      if (status === 'approved') unset.push('lingaGuessed')"""),
    # decide: "gender is right"
    (r"""      if (b.action === 'rename') {""",
     r"""      if (b.action === 'gender-ok') {                                            // the reviewer looked at a guessed gender and it is right
        const x = await query(env, '*[_id == $id][0]{_id}', {id: b.id})
        if (!x) return json({error: 'Draft not found'}, 404)
        await mutate(env, [{patch: {id: x._id, unset: ['lingaGuessed']}}])
        return json({ok: true})
      }
      if (b.action === 'rename') {"""),
    # pre-export: guessed genders not yet checked
    (r""""expert": count(*[${A} && expert == true])}""",
     r""""expert": count(*[${A} && expert == true]), "guessed": count(*[${A} && lingaGuessed == true])}"""),
    # new endpoints + the daily-job switch
    (r"""    if (path === '/api/gloss/agent-switch') {""",
     r"""    if (request.method === 'GET' && path === '/api/gloss/expert-list') {      // everything marked "needs expert", for a CSV file
      const rows = (await query(env, '*[_type == "glossaryDraft" && hidden != true && expert == true && status != "exported"] | order(lemma asc)[0...2000]{lemma, status, kind, source, "page": rawText[0].page, "pos": entry.pos, "linga": entry.linga, "tr": entry.translations, "printed": rawText[0].text, "by": expertBy}')) || []
      const j = (v) => (Array.isArray(v) ? v.join('; ') : String(v || ''))
      return json({rows: rows.map((x) => ({lemma: x.lemma, status: x.status, kind: x.kind, source: x.source, page: x.page, pos: x.pos, linga: x.linga, en: j(x.tr && x.tr.en), hi: j(x.tr && x.tr.hi), mr: j(x.tr && x.tr.mr), printed: x.printed, by: x.by}))})
    }
    if (request.method === 'POST' && path === '/api/gloss/backfill-gender') {  // gender for nouns that have none, from the ending; marked "guessed"; 300 per call
      const b = await request.json().catch(() => ({}))
      const st = b.status === 'pending' ? 'pending' : 'approved'
      const rows = (await query(env, `*[_type == "glossaryDraft" && hidden != true && status == $st && ${NOGENDER} && _id > $after] | order(_id asc)[0...300]{_id, _rev, lemma}`, {st, after: String(b.after || '')})) || []
      const todo = []
      for (const r of rows) { const g = guessLinga(r.lemma); if (g) todo.push({id: r._id, rev: r._rev, linga: g}) }
      for (const part of chunk(todo, 100)) await mutate(env, part.map((r) => ({patch: {id: r.id, ifRevisionID: r.rev, set: {'entry.linga': r.linga, lingaGuessed: true}}})))
      return json({ok: true, done: todo.length, after: rows.length ? rows[rows.length - 1]._id : '', finished: rows.length < 300})
    }
    if (path === '/api/gloss/agent-switch') {
      const swId = url.searchParams.get('which') === 'daily' ? 'glossDailySwitch' : 'glossAgentSwitch'"""),
    (r"""{_id: 'glossAgentSwitch', _type: 'glossAgentSwitch', paused""",
     r"""{_id: swId, _type: swId, paused"""),
    (r"""'*[_id == "glossAgentSwitch"][0]{paused, by, at}')""",
     r"""'*[_id == $i][0]{paused, by, at}', {i: swId})"""),
]

# ==================================================================================================
# SITE: GlossaryReview.jsx
# ==================================================================================================
SITE["review-app/src/GlossaryReview.jsx"] = [
    # helpers
    (r"""const PRESET_KEY = 'glossPresets', UNDO_KEY = 'glossUndo'""",
     r"""const PRESET_KEY = 'glossPresets', UNDO_KEY = 'glossUndo'
const SESS_KEY = 'glossSession'
const blankSess = () => ({day: new Date().toISOString().slice(0, 10), start: 0, approved: 0, rejected: 0, bulk: 0, expert: 0})
const readSess = () => { try { const v = JSON.parse(localStorage.getItem(SESS_KEY) || 'null'); if (v && v.day === blankSess().day) return v } catch (e) { /* storage off */ } return blankSess() }
const csvCell = (v) => `"${String(v == null ? '' : v).replace(/"/g, '""')}"`"""),

    # --- the card
    (r"""function Draft({d, status, onDone, api, post, onFind, picked, onPick, focused}) {""",
     r"""function Draft({d, status, onDone, api, post, onFind, picked, onPick, focused, onExpert}) {"""),
    (r"""onDone(d._id)""",
     r"""onDone(d._id, action)"""),
    (r"""setMarked(!marked) } catch (x) { setErr(x.message) } }""",
     r"""setMarked(!marked); if (onExpert) onExpert(!marked) } catch (x) { setErr(x.message) } }"""),
    (r"""  const renameWord = async () => {""",
     r"""  const [lgDone, setLgDone] = useState(false)
  const genderOk = async () => { try { await post('/api/gloss/decide', {id: d._id, action: 'gender-ok'}); setLgDone(true) } catch (x) { setErr(x.message) } }
  const renameWord = async () => {"""),
    (r"""gender guessed ({guess[1]}): check</small>}""",
     r"""gender guessed ({guess[1]}): check</small>}
            {d.lingaGuessed && !lgDone && <small style={{background: '#fff4d6', padding: '1px 6px', borderRadius: 4, marginLeft: 6}}>gender was filled in from the ending <a href="#" onClick={(x) => { x.preventDefault(); genderOk() }}>✓ it is right</a></small>}"""),
    (r"""onPick={pick} focused=""",
     r"""onPick={pick} onExpert={(on) => addSess({expert: on ? 1 : -1})} focused="""),

    # --- the list: state
    (r"""const [agentOff, setAgentOff] = useState(false)""",
     r"""const [agentOff, setAgentOff] = useState(false)
  const [dailyOff, setDailyOff] = useState(false)   // the daily glossary job is paused
  const [sess, setSess] = useState(readSess)        // today's review session (kept in this browser)
  const [showSess, setShowSess] = useState(false)"""),
    # session counting for bulk actions and their undo
    (r"""    const v = {to, ids, at: new Date().toISOString()}
    setUndoIds(v)""",
     r"""    const v = {to, ids, at: new Date().toISOString()}
    addSess({[to === 'approve' ? 'approved' : 'rejected']: ids.length, bulk: ids.length})
    setUndoIds(v)"""),
    (r"""      setUndoIds(null)
      try { localStorage.removeItem(UNDO_KEY)""",
     r"""      addSess({[undoIds.to === 'approve' ? 'approved' : 'rejected']: -undoIds.ids.length, bulk: -undoIds.ids.length})
      setUndoIds(null)
      try { localStorage.removeItem(UNDO_KEY)"""),
    (r"""  const done = (id) => {""",
     r"""  const done = (id, action) => { bump(action);"""),
    # daily job switch: load state
    (r"""useEffect(() => { api('/api/gloss/agent-switch').then((r) => setAgentOff(!!r.paused)).catch(() => {}) }, [])""",
     r"""useEffect(() => {
    api('/api/gloss/agent-switch').then((r) => setAgentOff(!!r.paused)).catch(() => {})
    api('/api/gloss/agent-switch?which=daily').then((r) => setDailyOff(!!r.paused)).catch(() => {})
  }, [])"""),
    # functions
    (r"""  const showProgress = () =>""",
     r"""  const addSess = (p) => setSess((s) => {
    const n = {...s, start: s.start || Date.now()}
    for (const k of Object.keys(p)) n[k] = (n[k] || 0) + p[k]
    try { localStorage.setItem(SESS_KEY, JSON.stringify(n)) } catch (e) { /* storage off */ }
    return n
  })
  const bump = (action) => { if (action === 'approve') addSess({approved: 1}); else if (action === 'reject') addSess({rejected: 1}) }
  const toggleDaily = async () => {
    const next = !dailyOff
    if (next && !window.confirm('Pause the daily glossary job? It will not write new draft entries until you resume it.')) return
    try { await post('/api/gloss/agent-switch?which=daily', {paused: next}); setDailyOff(next) } catch (x) { setMsg(x.message) }
  }
  const exportExpert = async () => {
    try {
      const r = await api('/api/gloss/expert-list')
      if (!r.rows || !r.rows.length) { setMsg('Nothing is marked “needs expert”.'); return }
      const head = ['Word', 'Status', 'Kind', 'Book', 'Page', 'Part of speech', 'Gender', 'English', 'Hindi', 'Marathi', 'Printed text', 'Marked by']
      const lines = [head.map(csvCell).join(',')].concat(r.rows.map((x) => [x.lemma, x.status, x.kind, x.source, x.page, x.pos, x.linga, x.en, x.hi, x.mr, x.printed, x.by].map(csvCell).join(',')))
      const blob = new Blob(['\ufeff' + lines.join('\r\n')], {type: 'text/csv;charset=utf-8'})
      const a = document.createElement('a')
      a.href = URL.createObjectURL(blob)
      a.download = `needs-expert-${new Date().toISOString().slice(0, 10)}.csv`
      document.body.appendChild(a); a.click(); a.remove()
      setMsg(`${r.rows.length} words saved to a CSV file (it opens in Excel).`)
    } catch (x) { setMsg(x.message) }
  }
  const backfillGender = async () => {
    if (!window.confirm('Fill the gender of every APPROVED noun that has none, from the way the word ends? They are marked “Gender guessed, to check” so you can look at them. Words whose ending says nothing stay empty.')) return
    setBusy(true); setMsg('')
    try {
      let total = 0, after = '', fin = false
      while (!fin) { const r = await post('/api/gloss/backfill-gender', {status: 'approved', after}); total += r.done; after = r.after; fin = r.finished; setMsg(`${total} filled…`) }
      setMsg(`${total} approved nouns got a guessed gender. Use the filter “Gender guessed, to check” on the Approved tab to look at them.`); load()
    } catch (x) { setMsg(x.message) }
    setBusy(false)
  }
  const showProgress = () =>"""),
    # quality filter option
    (r"""<option value="expert">Marked “needs expert”</option></select>""",
     r"""<option value="expert">Marked “needs expert”</option><option value="guessed">Gender guessed, to check</option></select>"""),
    # buttons
    (r"""{agentOff && <small className="muted"> the agent is paused</small>}""",
     r"""{agentOff && <small className="muted"> the agent is paused</small>}{' '}
          <button className="alt" onClick={toggleDaily}>{dailyOff ? '▶ Resume the daily glossary job' : '⏸ Pause the daily glossary job'}</button>
          <br /><button className="alt" onClick={() => setShowSess(!showSess)}>Session summary</button>{' '}
          <button className="alt" onClick={exportExpert}>Export “needs expert” list (CSV)</button>{' '}
          <button className="alt" disabled={busy} onClick={backfillGender}>Fill gender in approved nouns</button>"""),
    # pre-export line
    (r"""showApproved('', '', 'expert') }}>show</a>}</small>""",
     r"""showApproved('', '', 'expert') }}>show</a>}<br />
                {pre.guessed} genders filled in automatically, not checked yet {pre.guessed > 0 && <a href="#" onClick={(x) => { x.preventDefault(); showApproved('', '', 'guessed') }}>show</a>}</small>"""),
    # session panel
    (r"""        {prog && (""",
     r"""        {showSess && (
          <div style={{marginTop: 8, padding: '6px 8px', background: '#faf6ee', borderRadius: 6}}>
            <small><b>Today’s review session</b><br />
              {sess.approved} approved ({sess.bulk} of them in bulk) · {sess.rejected} rejected · {Math.max(sess.expert, 0)} marked “needs expert”<br />
              {sess.start ? `first decision at ${new Date(sess.start).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'})}` : 'no decisions yet today'}{c ? ` · ${c.pending} still to review` : ''}</small>{' '}
            <button className="alt" onClick={() => { const z = blankSess(); setSess(z); try { localStorage.setItem(SESS_KEY, JSON.stringify(z)) } catch (e) { /* storage off */ } }}>Start a new session</button>{' '}
            <button className="alt" onClick={() => setShowSess(false)}>Close</button>
          </div>
        )}
        {prog && ("""),
]

# ==================================================================================================
# KOSHA repo
# ==================================================================================================
KOSHA["job/review_agent.py"] = [
    # a fix that only changes the gender / part of speech is a real fix
    (r"""        if tr:
            fixed = {"translations": tr}
            if f.get("pos") in kz.POS:
                fixed["pos"] = f["pos"]
            if f.get("linga") in kz.LINGA + [""]:
                fixed["linga"] = f["linga"]""",
     r"""        extra = {}
        if f.get("pos") in kz.POS:
            extra["pos"] = f["pos"]
        if f.get("linga") in kz.LINGA + [""]:
            extra["linga"] = f["linga"]
        if tr or extra.get("linga"):                         # a gender-only fix is a real fix too
            fixed = dict({"translations": tr}, **extra)"""),
    (r"""        v, conf, reasons, fixed = ans["verdict"], ans["confidence"], list(ans["reasons"]), ans.get("fixed")
        if v == "ok" and fixed:                              # an "ok" with a different entry is a fix
            same = {k: [x.lower() for x in vals] for k, vals in fixed["translations"].items()} == {k: [x.lower() for x in vals] for k, vals in meanings_of(d.get("entry")).items()}
            v, fixed = ("ok", None) if same else ("fix", fixed)""",
     r"""        v, conf, reasons, fixed = ans["verdict"], ans["confidence"], list(ans["reasons"]), ans.get("fixed")
        if fixed and not fixed.get("translations"):          # gender-only fix: keep the meanings the draft already has
            fixed = dict(fixed, translations=meanings_of(d.get("entry")))
        if v == "ok" and fixed:                              # an "ok" with a different entry is a fix
            e0 = d.get("entry") or {}
            same_tr = {k: [x.lower() for x in vals] for k, vals in fixed["translations"].items()} == {k: [x.lower() for x in vals] for k, vals in meanings_of(e0).items()}
            same_meta = fixed.get("linga") in (None, e0.get("linga") or "") and fixed.get("pos") in (None, e0.get("pos"))
            v, fixed = ("ok", None) if (same_tr and same_meta) else ("fix", fixed)"""),
    (r'''Use only these languages: {langs}."""''',
     r'''Use only these languages: {langs}.
If the part of speech is a noun and the gender is "(none)", also give `fixed.linga` (masculine, feminine, neuter or any) when the printed grammar mark (पु. / स्त्री. / न. / त्रि.) shows it, or when the ending of the word makes it certain; otherwise leave linga empty. Never guess."""'''),
]

KOSHA["job/glossary_ai_daily.py"] = [
    (r"""def run_draft(a):
    kosh = kz.koshalaya()""",
     r"""def run_draft(a):
    kosh = kz.koshalaya()
    try:
        if kosh.query('*[_id == "glossDailySwitch"][0].paused') is True:
            log("glossary drafts: paused on the website (Glossary tab); nothing is drafted in this run")
            return
    except Exception:
        pass"""),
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
    ap = argparse.ArgumentParser(description="Fourth patch: session summary, expert export, gender backfill, agent gender fix, daily job pause (patch, dry-run, undo)")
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
