// Glossary draft review API (Cloudflare Pages Function). Sign-in is enforced by functions/_middleware.js (data.reviewer = signed-in name).
//   GET  /api/me   -> {user}
//
//   GET  /api/list?status=pending|approved|rejected|exported   -> {items, counts}   (60 drafts, most used first)
//   POST /api/decide  JSON {id, action: approve|reject|reopen, entry?: {pos, linga, translations}}
//
// The drafts are `glossaryDraft` documents in the KOSHALAYA Sanity project (written by job/glossary_ai_daily.py and
// pdf-import/kosha_pages.py). Variables (Cloudflare Pages > Settings > Variables and secrets):
//   KOSHALAYA_PROJECT_ID (Text), KOSHALAYA_TOKEN (Secret, an Editor token of the Koshalaya project), optional KOSHALAYA_DATASET, REVIEW_USERS.
const json = (body, status = 200) => new Response(JSON.stringify(body), {status, headers: {'Content-Type': 'application/json'}})

const POS = ['noun', 'pronoun', 'adjective', 'numeral', 'verb', 'participle', 'indeclinable', 'upasarga', 'nipata', 'dhatu', 'compound', 'prefix', 'suffix', 'other']
const LINGA = ['masculine', 'feminine', 'neuter', 'any']
const LANG_RE = /^[a-z]{2,3}$/
const ID_RE = /^gdraft-[a-f0-9]{16}$/
const STATUSES = ['pending', 'approved', 'rejected', 'exported']

const base = (env) => `https://${env.KOSHALAYA_PROJECT_ID}.api.sanity.io/v2024-01-01/data`
const ds = (env) => env.KOSHALAYA_DATASET || 'production'
const auth = (env) => ({Authorization: `Bearer ${env.KOSHALAYA_TOKEN}`, 'Content-Type': 'application/json'})

async function query(env, q, params = {}) {
  const r = await fetch(`${base(env)}/query/${ds(env)}`, {method: 'POST', headers: auth(env), body: JSON.stringify({query: q, params})})
  const j = await r.json().catch(() => ({}))
  if (!r.ok) throw new Error(j.error?.description || j.message || `Sanity ${r.status}`)
  return j.result
}
async function mutate(env, mutations) {
  const r = await fetch(`${base(env)}/mutate/${ds(env)}`, {method: 'POST', headers: auth(env), body: JSON.stringify({mutations})})
  const j = await r.json().catch(() => ({}))
  if (!r.ok) throw new Error(j.error?.description || j.message || `Sanity ${r.status}`)
}

const meanings = (v) => (Array.isArray(v) ? v : []).map((x) => String(x).replace(/\s+/g, ' ').trim().slice(0, 90)).filter(Boolean).slice(0, 8)

export async function onRequest({request, env, data}) {
  const miss = ['KOSHALAYA_PROJECT_ID', 'KOSHALAYA_TOKEN'].filter((k) => !env[k])
  if (miss.length) return json({error: `Setup problem: ${miss.join(', ')} not set in Cloudflare Pages (see GLOSSARY-AI.md).`}, 500)
  const url = new URL(request.url)
  const path = url.pathname.replace(/\/+$/, '')
  if (path === '/api/me') return json({user: data.reviewer})
  try {
    if (request.method === 'GET' && path === '/api/list') {
      const s = url.searchParams.get('status')
      const status = STATUSES.includes(s) ? s : 'pending'
      const items = await query(env, `*[_type == "glossaryDraft" && status == $s] | order(timesUsed desc, lemma asc)[0...60]
        {_id, _rev, kind, lemma, lemmaRoman, entryId, entry, timesUsed, contexts, source, rawText, reviewedBy, reviewedAt, editedBy}`, {s: status})
      const counts = await query(env, `{"pending": count(*[_type == "glossaryDraft" && status == "pending"]), "approved": count(*[_type == "glossaryDraft" && status == "approved"]),
        "rejected": count(*[_type == "glossaryDraft" && status == "rejected"]), "exported": count(*[_type == "glossaryDraft" && status == "exported"])}`)
      return json({items, counts})
    }
    if (request.method === 'POST' && path === '/api/decide') {
      const b = await request.json().catch(() => ({}))
      if (!ID_RE.test(b.id || '')) return json({error: 'Bad id'}, 400)
      const status = {approve: 'approved', reject: 'rejected', reopen: 'pending'}[b.action]
      if (!status) return json({error: 'Bad action'}, 400)
      const d = await query(env, '*[_id == $id][0]{_id, _rev, status, entry}', {id: b.id})
      if (!d) return json({error: 'Draft not found'}, 404)
      if (d.status === 'exported') return json({error: 'Already exported; it cannot be changed here.'}, 409)
      const set = {status, reviewedBy: data.reviewer, reviewedAt: new Date().toISOString()}
      const e = b.entry
      if (e && typeof e === 'object' && status === 'approved') {
        let changed = false
        if (e.pos !== undefined && POS.includes(e.pos) && e.pos !== d.entry?.pos) { set['entry.pos'] = e.pos; changed = true }
        if (e.linga !== undefined && (e.linga === '' || LINGA.includes(e.linga)) && (e.linga || '') !== (d.entry?.linga || '')) { set['entry.linga'] = e.linga; changed = true }
        if (e.translations && typeof e.translations === 'object') {
          const tr = {}
          for (const [k, v] of Object.entries(e.translations)) if (LANG_RE.test(k)) { const m = meanings(v); if (m.length) tr[k] = m }
          if (JSON.stringify(tr) !== JSON.stringify(d.entry?.translations || {})) { set['entry.translations'] = tr; changed = true }
        }
        if (changed) set.editedBy = data.reviewer
      }
      await mutate(env, [{patch: {id: d._id, ifRevisionID: d._rev, set}}])
      return json({ok: true})
    }
  } catch (err) {
    return json({error: String(err.message || err).slice(0, 300)}, 500)
  }
  return json({error: 'Not found'}, 404)
}
