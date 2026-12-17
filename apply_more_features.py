#!/usr/bin/env python3
"""
apply_more_features.py  -  second patch. Run it AFTER apply_pause_gender.py (it checks that).

Adds to the review site (samhitalay-automation) and the importer (koshalaya-automation):

 GLOSSARY TAB
  1. Gender guessed from the headword ending (-म् neuter, -ा/-ी/-ू feminine, -ः masculine), filled in
     and marked "gender guessed - check". Only for nouns that have no gender yet.
  2. Warning when you approve a noun without gender; bulk approve (selected / all in list / agent-OK)
     skips nouns without gender (tick box "skip nouns without gender", on by default).
  3. Keyboard: J / K next / previous card, A approve, R reject, G gender box, E needs-expert.
  4. Saved filter presets (stored in this browser).
  5. Quality filter: No meanings yet / Agent: probably not usable / Marked "needs expert".
  6. "Needs expert" flag on a draft (stays in To review, has its own filter).
  7. Link to the scanned page of the book on every draft that has printed text.
  8. Undo of the last bulk action (approve/reject selected, all in list, agent-OK).
  9. "Check before export": approved drafts without meanings / nouns without gender / still marked expert.
 10. Spot-check: 20 random approved drafts.
 11. Progress: decisions per day, drafts left, rough finish estimate.

 ADD KOSHA TAB + IMPORTER
 12. Progress bar for every book, "AI quota used up at ..." note.
 13. Book priority (High / Normal / Low): the importer reads high-priority books first.
 14. "Re-read N skipped pages" button (re-reads only the skipped pages).
 15. Telegram message when a book finishes, the AI quota is used up, or a book fails (optional, needs 2 secrets).

NOT included (needs more design or the data is not there): editing a headword, editing a book's settings
after it was added, pausing the review agent, daily quota counter.

Files touched
  SITE:  review-app/functions/api/gloss/[[path]].js, review-app/functions/api/kosha/[[path]].js,
         review-app/src/GlossaryReview.jsx, review-app/src/AddKosha.jsx
  KOSHA: job/kosha_pages.py, .github/workflows/kosha-import.yml

USAGE
  python apply_more_features.py --site C:\\path\\samhitalay-automation --kosha C:\\path\\koshalaya-automation --dry
  python apply_more_features.py --site ... --kosha ...             (apply; backups go to <repo>/.more_backup/<time>/)
  python apply_more_features.py --site ... --kosha ... --undo      (restore the last backup of THIS script)
  python apply_more_features.py --site ... --kosha ... --undo --dry
  Either --site or --kosha may be left out. Running twice is safe (already applied = skipped).
  All-or-nothing per repo: if any expected text is missing, nothing is written in that repo.

TELEGRAM (optional): create a bot with @BotFather, then in the GitHub repo koshalaya-automation >
  Settings > Secrets and variables > Actions add secrets TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID.
  Without them nothing is sent and nothing breaks.
"""
import argparse, difflib, json, shutil, sys, time
from pathlib import Path

BACKUP_DIR = ".more_backup"
SITE, KOSHA = {}, {}
SITE_REQUIRES = {
    "review-app/functions/api/kosha/[[path]].js": "/api/kosha/pause",
    "review-app/functions/api/gloss/[[path]].js": "params.linga",
    "review-app/src/GlossaryReview.jsx": "Any gender",
    "review-app/src/AddKosha.jsx": "Resume",
}
KOSHA_REQUIRES = {"job/kosha_pages.py": "_halted"}

# ==================================================================================================
# SITE 1: gloss API
# ==================================================================================================
G = "review-app/functions/api/gloss/[[path]].js"
SITE[G] = [
    # constants
    (r'''const STATUSES = ['pending', 'approved', 'rejected', 'exported']
''',
     r'''const STATUSES = ['pending', 'approved', 'rejected', 'exported']
const NOMEAN = '(!defined(entry.translations.en) && !defined(entry.translations.hi) && !defined(entry.translations.mr) && !defined(entry.senses[0].translations))'
const NOGENDER = '(entry.pos == "noun" && (!defined(entry.linga) || entry.linga == ""))'
'''),
    # expert flag is returned with every draft
    ("autoDecided, approvedVia'", "autoDecided, approvedVia, expert'"),
    # filters: quality + skip nouns without gender
    (r'''  else if (linga && LINGA.includes(linga)) { conds.push('entry.linga == $linga'); params.linga = linga }
  return {conds, params}''',
     r'''  else if (linga && LINGA.includes(linga)) { conds.push('entry.linga == $linga'); params.linga = linga }
  const quality = sp.get('quality')
  if (quality === 'nomeaning') conds.push(NOMEAN)
  else if (quality === 'unusable') conds.push('agent.verdict == "reject"')
  else if (quality === 'expert') conds.push('expert == true')
  if (sp.get('skipnl') === '1') conds.push('!' + NOGENDER)               // bulk approve leaves nouns without gender alone
  return {conds, params}'''),
    # bulk by filter: new filter fields + ids back (for undo)
    (r'''agent: f.agent || '', linga: f.linga || ''})''',
     r'''agent: f.agent || '', linga: f.linga || '', quality: f.quality || '', skipnl: f.skipnl ? '1' : ''})'''),
    (r'''return json({ok: true, done: rows.length, remaining})''',
     r'''return json({ok: true, done: rows.length, remaining, ids: rows.map((r) => r._id)})'''),
    # bulk by ids: skip nouns without gender when approving, ids back
    (r'''const rows = ids.length ? await query(env, '*[_id in $ids && _type == "glossaryDraft" && status != "exported"]{_id, _rev}', {ids}) : []''',
     r'''const skip = to === 'approved' && b.skipNoGender ? ' && !' + NOGENDER : ''
        const rows = ids.length ? await query(env, '*[_id in $ids && _type == "glossaryDraft" && status != "exported"' + skip + ']{_id, _rev}', {ids}) : []'''),
    (r'''return json({ok: true, done: rows.length})''',
     r'''return json({ok: true, done: rows.length, skipped: ids.length - rows.length, ids: rows.map((r) => r._id)})'''),
    # agent-OK bulk: skip nouns without gender, ids back
    (r'''&& agent.audit != true][0...${limit}]''',
     r'''&& agent.audit != true && !${NOGENDER}][0...${limit}]'''),
    (r'''return json({ok: true, approved: rows.length})''',
     r'''return json({ok: true, approved: rows.length, ids: rows.map((r) => r._id)})'''),
    # decide: needs-expert flag
    (r'''      const status = {approve: 'approved', reject: 'rejected', reopen: 'pending'}[b.action]
''',
     r'''      if (b.action === 'expert' || b.action === 'unexpert') {                  // "needs expert": the draft stays in To review, only flagged
        const x = await query(env, '*[_id == $id][0]{_id, _rev, status}', {id: b.id})
        if (!x) return json({error: 'Draft not found'}, 404)
        if (x.status === 'exported') return json({error: 'Already exported; it cannot be changed here.'}, 409)
        await mutate(env, [{patch: {id: x._id, ifRevisionID: x._rev, ...(b.action === 'expert' ? {set: {expert: true, expertBy: data.reviewer}} : {unset: ['expert', 'expertBy']})}}])
        return json({ok: true})
      }
      const status = {approve: 'approved', reject: 'rejected', reopen: 'pending'}[b.action]
'''),
    # new endpoints: preexport, spotcheck, progress
    (r'''    if (request.method === 'GET' && path === '/api/gloss/agent-stats') {''',
     r'''    if (request.method === 'GET' && path === '/api/gloss/preexport') {        // what is still wrong in the approved drafts
      const A = '_type == "glossaryDraft" && hidden != true && status == "approved"'
      const out = await query(env, `{"total": count(*[${A}]), "noMeaning": count(*[${A} && ${NOMEAN}]),
        "nounNoGender": count(*[${A} && ${NOGENDER}]), "expert": count(*[${A} && expert == true])}`)
      return json(out)
    }
    if (request.method === 'GET' && path === '/api/gloss/spotcheck') {         // random approved drafts, to see whether bulk approving let mistakes through
      const n = Math.min(Math.max(parseInt(url.searchParams.get('n'), 10) || 20, 5), 50)
      const H = '_type == "glossaryDraft" && hidden != true'
      const ids = (await query(env, `*[${H} && status == "approved"]._id`)) || []
      const pool = [...ids], pick = []
      while (pick.length < n && pool.length) pick.push(pool.splice(Math.floor(Math.random() * pool.length), 1)[0])
      const items = pick.length ? await query(env, `*[_id in $ids]{${FIELDS}}`, {ids: pick}) : []
      for (const it of items) it.dups = []
      const counts = await query(env, `{"pending": count(*[${H} && status == "pending"]), "approved": count(*[${H} && status == "approved"]),
        "rejected": count(*[${H} && status == "rejected"]), "exported": count(*[${H} && status == "exported"])}`)
      return json({items, counts, total: ids.length, offset: 0, limit: n, spot: true})
    }
    if (request.method === 'GET' && path === '/api/gloss/progress') {          // how fast the reviewers work (decisions by people, last 14 days)
      const since = new Date(Date.now() - 14 * 864e5).toISOString()
      const rows = (await query(env, '*[_type == "glossaryDraft" && hidden != true && status in ["approved", "rejected", "exported"] && reviewedAt > $s && autoDecided != true]{status, reviewedAt}', {s: since})) || []
      const byDay = {}
      for (const r of rows) {
        const k = String(r.reviewedAt).slice(0, 10)
        const o = byDay[k] || (byDay[k] = {approved: 0, rejected: 0})
        if (r.status === 'rejected') o.rejected++; else o.approved++
      }
      const days = Object.entries(byDay).sort().map(([day, v]) => ({day, ...v}))
      const pending = await query(env, 'count(*[_type == "glossaryDraft" && hidden != true && status == "pending"])')
      const last = days.slice(-7)
      const perDay = last.length ? Math.round(last.reduce((s, x) => s + x.approved + x.rejected, 0) / last.length) : 0
      return json({days, pending, perDay, etaDays: perDay ? Math.ceil(pending / perDay) : null})
    }
    if (request.method === 'GET' && path === '/api/gloss/agent-stats') {'''),
]

# ==================================================================================================
# SITE 2: kosha API
# ==================================================================================================
K = "review-app/functions/api/kosha/[[path]].js"
SITE[K] = [
    (r'''draftsNew, draftsAdd, headwords, requestedBy, requestedAt, updatedAt, lastRunUrl,''',
     r'''draftsNew, draftsAdd, headwords, requestedBy, requestedAt, updatedAt, lastRunUrl, quotaHitAt, priority,'''),
    (r'''    if (path === '/api/kosha/pause') {''',
     r'''    if (path === '/api/kosha/priority') {                                  // which book the importer reads first (1 high, 0 normal, -1 low)
      const slug = clean(b.slug, 80), pr = [-1, 0, 1].includes(Number(b.priority)) ? Number(b.priority) : 0
      const d = await query(env, '*[_type == "koshaJob" && slug == $s][0]{_id}', {s: slug})
      if (!d) return json({error: 'Kosha not found'}, 404)
      await mutate(env, [{patch: {id: d._id, set: {priority: pr}}}])
      return json({ok: true})
    }
    if (path === '/api/kosha/retry-skipped') {                             // read again only the pages the AI could not read
      const slug = clean(b.slug, 80)
      const d = await query(env, '*[_type == "koshaJob" && slug == $s][0]{_id, status, skippedPages}', {s: slug})
      if (!d) return json({error: 'Kosha not found'}, 404)
      if (d.status === 'reading' || d.status === 'queued') return json({error: 'Pause the book first (or wait until it is idle), then re-read the skipped pages.'}, 409)
      if (!(d.skippedPages || []).length) return json({error: 'This book has no skipped pages.'}, 400)
      await mutate(env, [{patch: {id: d._id, set: {retryPages: d.skippedPages, status: 'queued', message: `Waiting to re-read ${d.skippedPages.length} skipped pages`, updatedAt: new Date().toISOString()}}}])
      await dispatch(env, {job: slug})
      return json({ok: true})
    }
    if (path === '/api/kosha/pause') {'''),
]

# ==================================================================================================
# SITE 3: AddKosha.jsx
# ==================================================================================================
SITE["review-app/src/AddKosha.jsx"] = [
    (r'''  const pause = async (slug) =>''',
     r'''  const setPriority = async (slug, priority) => { try { await post('/api/kosha/priority', {slug, priority}); setTimeout(load, 1000) } catch (x) { setErr(x.message) } }
  const retry = async (slug) => { if (!window.confirm('Read the skipped pages again? Only those pages are read.')) return; try { await post('/api/kosha/retry-skipped', {slug}); setTimeout(load, 3000) } catch (x) { setErr(x.message) } }
  const pause = async (slug) =>'''),
    (r'''            <small>
              {j.pagesTotal ?''',
     r'''            {j.pagesTotal > 0 && <progress value={j.pagesRead || 0} max={j.pagesTotal} style={{width: '100%', height: 8}} />}
            <small>
              {j.pagesTotal ?'''),
    (r'''{j.message && <small className="muted">{j.message}</small>}<br />''',
     r'''{j.message && <small className="muted">{j.message}</small>}<br />
            {j.quotaHitAt && Date.now() - new Date(j.quotaHitAt).getTime() < 864e5 && <><small className="muted">The AI quota was used up {when(j.quotaHitAt)}. The daily run (10:00 UTC) or “Resume” tries again.</small><br /></>}'''),
    (r'''</label>{j.hidden && <small className="muted"> drafts hidden: not in Glossary, not exported </small>}''',
     r'''</label>{j.hidden && <small className="muted"> drafts hidden: not in Glossary, not exported </small>}
            <select value={j.priority || 0} onChange={(e) => setPriority(j.slug, Number(e.target.value))} title="Which book the importer reads first when several are waiting" style={{width: 'auto'}}>
              <option value={1}>High priority</option><option value={0}>Normal</option><option value={-1}>Low priority</option>
            </select>{' '}'''),
    (r'''onClick={() => remove(j.slug, j.name)}>Remove book</button>}''',
     r'''onClick={() => remove(j.slug, j.name)}>Remove book</button>}{' '}
            {(j.skippedPages || []).length > 0 && ['drafts_ready', 'paused', 'stopped', 'error'].includes(j.status) && <button type="button" className="alt" onClick={() => retry(j.slug)}>Re-read {(j.skippedPages || []).length} skipped pages</button>}'''),
]

# ==================================================================================================
# SITE 4: GlossaryReview.jsx
# ==================================================================================================
SITE["review-app/src/GlossaryReview.jsx"] = [
    # --- imports + helpers
    (r'''import {useEffect, useState} from 'react'
''',
     r'''import {useEffect, useRef, useState} from 'react'
'''),
    (r'''const LINGA = ['', 'masculine', 'feminine', 'neuter', 'any']
''',
     r'''const LINGA = ['', 'masculine', 'feminine', 'neuter', 'any']
// gender guessed from the way the headword ends: only a hint, the reviewer checks it
const guessLinga = (w) => {
  const s = String(w || '').replace(/[^\u0900-\u097f]/g, '')
  if (/\u092e\u094d$/.test(s)) return ['neuter', 'ends in -म्']
  if (/[\u093e\u0940\u0942]$/.test(s)) return ['feminine', 'ends in -ा / -ी / -ू']
  if (/\u0903$/.test(s)) return ['masculine', 'ends in -ः; words like -तिः are feminine']
  return null
}
const leafLink = (url, n) => { const m = String(url || '').match(/archive\.org\/(?:details|download)\/([^/?#]+)/); return m && Number(n) > 0 ? `https://archive.org/details/${m[1]}/page/n${Number(n) - 1}/mode/1up` : '' }
let koshaUrls = null                                  // kosha slug -> link of the scanned book, asked once
const loadKoshaUrls = (api) => koshaUrls || (koshaUrls = api('/api/kosha/jobs').then((r) => Object.fromEntries((r.jobs || []).map((j) => [j.slug, j.url]))).catch(() => { koshaUrls = null; return {} }))
const PRESET_KEY = 'glossPresets', UNDO_KEY = 'glossUndo'
const readPresets = () => { try { return JSON.parse(localStorage.getItem(PRESET_KEY) || '[]') } catch (e) { return [] } }
const writePresets = (p) => { try { localStorage.setItem(PRESET_KEY, JSON.stringify(p)) } catch (e) { /* storage off */ } }
'''),

    # --- the card (Draft)
    (r'''function Draft({d, status, onDone, api, post, onFind, picked, onPick}) {''',
     r'''function Draft({d, status, onDone, api, post, onFind, picked, onPick, focused}) {'''),
    (r'''  const [linga, setLinga] = useState(e.linga || '')''',
     r'''  const guess = !e.linga && (e.pos || 'noun') === 'noun' ? guessLinga(d.lemma) : null
  const [linga, setLingaRaw] = useState(e.linga || (guess ? guess[0] : ''))
  const [guessed, setGuessed] = useState(!!guess)              // true until the reviewer touches the gender box
  const setLinga = (v) => { setGuessed(false); setLingaRaw(v) }
  const lingaRef = useRef(null)
  const cardRef = useRef(null)
  const [bookUrl, setBookUrl] = useState('')'''),
    (r'''  const decide = async (action, extra = {}) => {
    setBusy(true); setErr('')
''',
     r'''  const decide = async (action, extra = {}) => {
    if (action === 'approve' && editable && pos === 'noun' && !linga && !window.confirm('This noun has no gender. Approve it anyway?')) return
    setBusy(true); setErr('')
'''),
    (r'''  const dups = d.dups || []
  return (
    <div className="card">''',
     r'''  const dups = d.dups || []
  const [marked, setMarked] = useState(!!d.expert)
  const flagExpert = async () => { try { await post('/api/gloss/decide', {id: d._id, action: marked ? 'unexpert' : 'expert'}); setMarked(!marked) } catch (x) { setErr(x.message) } }
  useEffect(() => { if (d.kosha) loadKoshaUrls(api).then((m) => setBookUrl(m[d.kosha] || '')) }, [])
  useEffect(() => {                                           // keyboard: A approve, R reject, G gender, E needs-expert (J / K are handled by the list)
    if (!focused) return undefined
    if (cardRef.current) cardRef.current.scrollIntoView({block: 'center', behavior: 'smooth'})
    const onKey = (ev) => {
      if (ev.ctrlKey || ev.metaKey || ev.altKey) return
      const t = ev.target && ev.target.tagName
      if (t === 'INPUT' || t === 'TEXTAREA' || t === 'SELECT') return
      const k = String(ev.key).toLowerCase()
      if (!editable || busy) return
      if (k === 'a') { ev.preventDefault(); decide('approve') }
      else if (k === 'r') { ev.preventDefault(); decide('reject') }
      else if (k === 'g' && lingaRef.current) { ev.preventDefault(); lingaRef.current.focus() }
      else if (k === 'e') { ev.preventDefault(); flagExpert() }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  })
  return (
    <div className="card" ref={cardRef} style={focused ? {outline: '2px solid #7a3b12'} : undefined}>'''),
    (r'''<small>{d.lemmaRoman}</small>{' '}''',
     r'''<small>{d.lemmaRoman}</small>{' '}{marked && <small style={{background: '#e8f0fe', padding: '1px 6px', borderRadius: 4}}>🔎 needs expert</small>}{' '}'''),
    (r'''<select value={linga} onChange={(x) => setLinga(x.target.value)}>{LINGA.map((l) => <option key={l} value={l}>{l || '(no gender)'}</option>)}</select>''',
     r'''<select ref={lingaRef} value={linga} onChange={(x) => setLinga(x.target.value)}>{LINGA.map((l) => <option key={l} value={l}>{l || '(no gender)'}</option>)}</select>
            {guessed && guess && pos === 'noun' && linga && <small style={{background: '#fff4d6', padding: '1px 6px', borderRadius: 4, marginLeft: 6}}>gender guessed ({guess[1]}): check</small>}'''),
    (r'''✖ Reject</button></>}''',
     r'''✖ Reject</button>{' '}<button className="alt" disabled={busy} onClick={flagExpert}>{marked ? '↩ Not for the expert' : '🔎 Needs expert'}</button></>}'''),
    (r'''{raw ? 'Hide' : 'Show'} the printed text read from the book</a></small>''',
     r'''{raw ? 'Hide' : 'Show'} the printed text read from the book</a>{leafLink(bookUrl, d.rawText[0].page) && <> · <a href={leafLink(bookUrl, d.rawText[0].page)} target="_blank" rel="noreferrer">Open the scanned page {d.rawText[0].page}</a></>}</small>'''),
    (r'''{raw && d.rawText.map((r, i) => <div key={i}><small>p. {r.page}: {r.text}</small></div>)}''',
     r'''{raw && d.rawText.map((r, i) => <div key={i}><small>p. {leafLink(bookUrl, r.page) ? <a href={leafLink(bookUrl, r.page)} target="_blank" rel="noreferrer">{r.page}</a> : r.page}: {r.text}</small></div>)}'''),
    (r'''onFind={find} picked={sel.has(d._id)} onPick={pick} />''',
     r'''onFind={find} picked={sel.has(d._id)} onPick={pick} focused={pendingView && !!items[cur] && items[cur]._id === d._id} />'''),

    # --- the list
    (r'''  const [linga, setLinga] = useState('')   // '' any | 'none' no gender set | masculine / feminine / neuter / any
''',
     r'''  const [linga, setLinga] = useState('')   // '' any | 'none' no gender set | masculine / feminine / neuter / any
  const [quality, setQuality] = useState('')   // '' | nomeaning | unusable | expert
  const [skipNl, setSkipNl] = useState(true)   // bulk approve leaves nouns without gender alone
  const [cur, setCur] = useState(0)            // the card the keys J / K / A / R / G / E act on
  const [spot, setSpot] = useState(false)      // spot check of random approved drafts
  const [presets, setPresets] = useState(readPresets)
  const [pre, setPre] = useState(null)         // "check before export"
  const [prog, setProg] = useState(null)       // progress
  const [undoIds, setUndoIds] = useState(() => { try { return JSON.parse(localStorage.getItem(UNDO_KEY) || 'null') } catch (e) { return null } })
'''),
    (r'''${linga ? `&linga=${linga}` : ''}`''',
     r'''${linga ? `&linga=${linga}` : ''}${quality ? `&quality=${quality}` : ''}`'''),
    (r'''api(`/api/gloss/list?status=${shown}''',
     r'''api(spot ? '/api/gloss/spotcheck?n=20' : `/api/gloss/list?status=${shown}'''),
    (r'''${filterQs}`).then(setData).catch((x) => setErr(x.message))''',
     r'''${filterQs}`).then((r) => { setData(r); setCur(0) }).catch((x) => setErr(x.message))'''),
    (r'''useEffect(load, [status, agent, q, kosha, kind, pos, linga, limit])''',
     r'''useEffect(load, [status, agent, q, kosha, kind, pos, linga, quality, spot, limit])'''),
    (r'''  useEffect(() => { api('/api/gloss/facets').then((r) => setFacets(r.koshas || [])).catch(() => {}) }, [])
''',
     r'''  useEffect(() => { api('/api/gloss/facets').then((r) => setFacets(r.koshas || [])).catch(() => {}) }, [])
  useEffect(() => {                                           // keyboard: J / K move between the cards
    const onKey = (ev) => {
      if (ev.ctrlKey || ev.metaKey || ev.altKey) return
      const t = ev.target && ev.target.tagName
      if (t === 'INPUT' || t === 'TEXTAREA' || t === 'SELECT') return
      const n = (data && data.items ? data.items.length : 1) - 1
      if (ev.key === 'j') setCur((c) => Math.min(c + 1, Math.max(n, 0)))
      else if (ev.key === 'k') setCur((c) => Math.max(c - 1, 0))
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  })
'''),
    # bulk by ticked cards
    (r'''{action: 'decide-ids', to, ids}); setMsg(`${r.done} ${to === 'approve' ? 'approved' : 'rejected'}.`)''',
     r'''{action: 'decide-ids', to, ids, skipNoGender: skipNl}); remember(to, r.ids); setMsg(`${r.done} ${to === 'approve' ? 'approved' : 'rejected'}.${r.skipped ? ` ${r.skipped} skipped (nouns without gender).` : ''}`)'''),
    # bulk by filter
    (r'''let total = 0, left = 1
''',
     r'''let total = 0, left = 1, all = []
'''),
    (r'''filter: {kosha, kind, pos, linga, agent, q}''',
     r'''filter: {kosha, kind, pos, linga, quality, skipnl: to === 'approve' && skipNl, agent, q}'''),
    (r'''total += r.done; left = r.done ? r.remaining : 0''',
     r'''total += r.done; all.push(...(r.ids || [])); left = r.done ? r.remaining : 0'''),
    (r'''${left ? `, ${left} to go…` : '.'}`)
      }
      load()''',
     r'''${left ? `, ${left} to go…` : '.'}`)
      }
      remember(to, all)
      load()'''),
    # agent-OK bulk
    (r'''{action: 'approve-agent-ok', limit: 50}); setMsg(''',
     r'''{action: 'approve-agent-ok', limit: 50}); remember('approve', r.ids); setMsg('''),
    # helpers before the agent-stats effect
    (r'''  useEffect(() => { api('/api/gloss/agent-stats')''',
     r'''  const remember = (to, ids) => {                             // the last bulk action can be undone (kept in this browser)
    if (!ids || !ids.length) return
    const v = {to, ids, at: new Date().toISOString()}
    setUndoIds(v)
    try { localStorage.setItem(UNDO_KEY, JSON.stringify(v)) } catch (e) { /* storage off */ }
  }
  const undo = async () => {
    if (!undoIds || !window.confirm(`Undo the last bulk ${undoIds.to === 'approve' ? 'approve' : 'reject'} of ${undoIds.ids.length} drafts? They go back to “To review”.`)) return
    setBusy(true); setMsg('')
    try {
      for (let i = 0; i < undoIds.ids.length; i += 200) await post('/api/gloss/bulk', {action: 'decide-ids', to: 'reopen', ids: undoIds.ids.slice(i, i + 200)})
      setUndoIds(null)
      try { localStorage.removeItem(UNDO_KEY) } catch (e) { /* storage off */ }
      setMsg('Undone.'); load()
    } catch (x) { setMsg(x.message) }
    setBusy(false)
  }
  useEffect(() => { api('/api/gloss/agent-stats')'''),
    (r'''  const c = data?.counts
  return (''',
     r'''  const applyPreset = (i) => {
    const p = presets[Number(i)]
    if (!p) return
    setQ(''); setQInput(''); setSpot(false)
    setStatus(p.status || 'pending'); setAgent(p.agent || ''); setKosha(p.kosha || ''); setKind(p.kind || ''); setPos(p.pos || ''); setLinga(p.linga || ''); setQuality(p.quality || '')
  }
  const savePreset = () => {
    const name = window.prompt('Name for the filters now set (book, new/additions, part of speech, gender, quality, agent):')
    if (!name || !name.trim()) return
    const next = [...presets.filter((p) => p.name !== name.trim()), {name: name.trim(), status, agent, kosha, kind, pos, linga, quality}]
    setPresets(next); writePresets(next)
  }
  const removePreset = () => {
    const name = window.prompt('Delete which preset? Type its name:\n' + presets.map((p) => p.name).join('\n'))
    if (!name) return
    const next = presets.filter((p) => p.name !== name.trim())
    setPresets(next); writePresets(next)
  }
  const checkExport = () => { setPre({loading: true}); api('/api/gloss/preexport').then(setPre).catch((x) => setPre({error: x.message})) }
  const showProgress = () => { setProg({loading: true}); api('/api/gloss/progress').then(setProg).catch((x) => setProg({error: x.message})) }
  const showApproved = (p, l, qy) => { setSpot(false); setQ(''); setQInput(''); setStatus('approved'); setAgent(''); setPos(p); setLinga(l); setQuality(qy) }
  const c = data?.counts
  return ('''),
    (r'''onClick={() => { setQ(''); setQInput(''); setStatus(k) }}''',
     r'''onClick={() => { setSpot(false); setQ(''); setQInput(''); setStatus(k) }}'''),
    (r'''          <select value={limit} onChange=''',
     r'''          <select value={quality} onChange={(x) => setQuality(x.target.value)}><option value="">Any quality</option><option value="nomeaning">No meanings yet</option><option value="unusable">Agent: probably not usable</option><option value="expert">Marked “needs expert”</option></select>{' '}
          <select value={limit} onChange='''),
    (r'''{(kosha || kind || pos || linga) && <> <button className="alt" onClick={() => { setKosha(''); setKind(''); setPos(''); setLinga('') }}>''',
     r'''{(kosha || kind || pos || linga || quality) && <> <button className="alt" onClick={() => { setKosha(''); setKind(''); setPos(''); setLinga(''); setQuality('') }}>'''),
    (r'''        </div>
        {pendingView && data && items.length > 0 && (''',
     r'''        </div>
        <div style={{marginTop: 6}}>
          <small>Presets</small>{' '}
          <select value="" onChange={(x) => applyPreset(x.target.value)}><option value="">Choose…</option>{presets.map((p, i) => <option key={i} value={i}>{p.name}</option>)}</select>{' '}
          <button className="alt" onClick={savePreset}>Save these filters</button>{' '}
          {presets.length > 0 && <button className="alt" onClick={removePreset}>Delete a preset</button>}
          <span style={{marginLeft: 14}} />
          <button className="alt" onClick={checkExport}>Check before export</button>{' '}
          <button className="alt" onClick={() => { if (!spot) setStatus('approved'); setSpot(!spot) }}>{spot ? 'Leave the spot check' : 'Spot-check 20 approved'}</button>{' '}
          <button className="alt" onClick={showProgress}>Progress</button>
          {undoIds && <> <button className="alt" disabled={busy} onClick={undo}>↶ Undo last bulk ({undoIds.ids.length})</button></>}
          <br /><small className="muted">Keys: J / K next or previous card · A approve · R reject · G gender box · E needs expert</small>
        </div>
        {pre && (
          <div style={{marginTop: 8, padding: '6px 8px', background: '#faf6ee', borderRadius: 6}}>
            {pre.loading ? <small>Checking…</small> : pre.error ? <small>{pre.error}</small> : (
              <small><b>Approved drafts waiting for export ({pre.total})</b><br />
                {pre.noMeaning} without any meaning {pre.noMeaning > 0 && <a href="#" onClick={(x) => { x.preventDefault(); showApproved('', '', 'nomeaning') }}>show</a>}<br />
                {pre.nounNoGender} nouns without gender {pre.nounNoGender > 0 && <a href="#" onClick={(x) => { x.preventDefault(); showApproved('noun', 'none', '') }}>show</a>}<br />
                {pre.expert} still marked “needs expert” {pre.expert > 0 && <a href="#" onClick={(x) => { x.preventDefault(); showApproved('', '', 'expert') }}>show</a>}</small>
            )}{' '}<button className="alt" onClick={() => setPre(null)}>Close</button>
          </div>
        )}
        {prog && (
          <div style={{marginTop: 8, padding: '6px 8px', background: '#faf6ee', borderRadius: 6}}>
            {prog.loading ? <small>Counting…</small> : prog.error ? <small>{prog.error}</small> : (
              <small><b>Decisions by people, last 14 days</b><br />
                {prog.days.length ? prog.days.map((x) => `${x.day.slice(5)}: ${x.approved + x.rejected}`).join(' · ') : 'none yet'}<br />
                {prog.pending} drafts left to review{prog.perDay ? ` · about ${prog.perDay} per working day lately, so roughly ${prog.etaDays} working days to go` : ''}</small>
            )}{' '}<button className="alt" onClick={() => setProg(null)}>Close</button>
          </div>
        )}
        {pendingView && data && items.length > 0 && ('''),
    (r'''<button className="alt" disabled={busy} onClick={() => bulkFilter('reject')}>Reject all {data.total} in this list</button>''',
     r'''<button className="alt" disabled={busy} onClick={() => bulkFilter('reject')}>Reject all {data.total} in this list</button>{' '}
            <label style={{display: 'inline-flex', alignItems: 'center', gap: 4, cursor: 'pointer'}}><input type="checkbox" style={{width: 'auto', margin: 0}} checked={skipNl} onChange={(x) => setSkipNl(x.target.checked)} /> <small>when approving in bulk, skip nouns without gender</small></label>'''),
]

# ==================================================================================================
# KOSHA repo: importer
# ==================================================================================================
P = "job/kosha_pages.py"
KOSHA[P] = [
    ("pdfLast, status, '", "pdfLast, status, priority, '"),
    (r'''"pdf_last": d.get("pdfLast"), "source_status": "verify",''',
     r'''"pdf_last": d.get("pdfLast"), "_priority": d.get("priority") or 0, "source_status": "verify",'''),
    (r'''def _halted(kosh, prof):''',
     r'''def _notify(text):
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


def _halted(kosh, prof):'''),
    (r'''        report(prof, status="error", message=str(e.code)[:300])''',
     r'''        report(prof, status="error", message=str(e.code)[:300])
        _notify(f"❌ {prof['_name']}: {str(e.code)[:300]}")'''),
    (r'''        report(prof, status="error", message=" ".join(str(e).split())[:300])''',
     r'''        report(prof, status="error", message=" ".join(str(e).split())[:300])
        _notify(f"❌ {prof['_name']}: {' '.join(str(e).split())[:300]}")'''),
    (r'''def _run(prof, a):''',
     r'''def _retry_skipped(prof, kosh, st, first, last):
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


def _run(prof, a):'''),
    (r'''{nextPage, carry, skippedPages, draftsNew, draftsAdd, mainHead}''',
     r'''{nextPage, carry, skippedPages, draftsNew, draftsAdd, mainHead, retryPages}'''),
    (r'''    nxt = max(int(st.get("nextPage") or first), first)
''',
     r'''    if st.get("retryPages"):                              # "Re-read skipped pages" was pressed on the website
        _retry_skipped(prof, kosh, st, first, last)
        return
    nxt = max(int(st.get("nextPage") or first), first)
'''),
    (r'''        fields["mainHead"] = lazy.get("main", "")''',
     r'''        fields["mainHead"] = lazy.get("main", "")
        if stopped.startswith("the AI is out of quota"):
            fields["quotaHitAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())'''),
    (r'''        report(prof, unset=None if carry else ["carry"], **fields)''',
     r'''        report(prof, unset=None if carry else ["carry"], **fields)
        if finished:
            _notify(f"✅ {prof['_name']}: every page is read. The drafts are in the Glossary tab.")
        elif stopped.startswith("the AI is out of quota"):
            _notify(f"⏳ {prof['_name']}: the AI quota is used up after page {done_to}. The next daily run continues.")'''),
    (r'''            report(prof, status="reading", message=f"Stopped before the first page: {stopped}. The next run continues.")''',
     r'''            report(prof, status="reading", message=f"Stopped before the first page: {stopped}. The next run continues.",
                   **({"quotaHitAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())} if stopped.startswith("the AI is out of quota") else {}))'''),
    (r'''    seen = set()
    for prof in profs:''',
     r'''    profs.sort(key=lambda x: -(x.get("_priority") or 0))     # High priority books first (stable: the rest keeps its order)
    seen = set()
    for prof in profs:'''),
]
KOSHA[".github/workflows/kosha-import.yml"] = [
    (r'''      KOSHALAYA_PROJECT_ID: ${{ vars.KOSHALAYA_PROJECT_ID }}
''',
     r'''      KOSHALAYA_PROJECT_ID: ${{ vars.KOSHALAYA_PROJECT_ID }}
      TELEGRAM_BOT_TOKEN: ${{ secrets.TELEGRAM_BOT_TOKEN }}
      TELEGRAM_CHAT_ID: ${{ secrets.TELEGRAM_CHAT_ID }}
'''),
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
    ap = argparse.ArgumentParser(description="Second patch: glossary helpers, importer extras (patch, dry-run, undo)")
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
