import {useEffect, useState} from 'react'

// "Glossary" tab: drafts for Koshalaya written by the daily glossary job and the kosha import.
// A reviewer checks the meanings, can change part of speech / gender / meanings, then Approve or Reject.
// Approved drafts are exported (Actions > "Glossary drafts" > mode export) as a patch for sanskrit_glossary.py.
// Data: GET /api/list, POST /api/decide  (functions/api/[[path]].js)
const POS = ['noun', 'pronoun', 'adjective', 'numeral', 'verb', 'participle', 'indeclinable', 'upasarga', 'nipata', 'dhatu', 'compound', 'prefix', 'suffix', 'other']
const LINGA = ['', 'masculine', 'feminine', 'neuter', 'any']
const LANG = {en: 'English', hi: 'Hindi', mr: 'Marathi', gu: 'Gujarati', ta: 'Tamil', te: 'Telugu', kn: 'Kannada', ml: 'Malayalam', bn: 'Bengali', la: 'Latin', sa: 'Sanskrit', si: 'Sinhala', pi: 'Pali', pa: 'Punjabi', or: 'Odia', ne: 'Nepali', ur: 'Urdu', as: 'Assamese', sd: 'Sindhi', bo: 'Tibetan', fa: 'Persian', ar: 'Arabic', de: 'German', fr: 'French'}
const TABS = [['pending', 'To review'], ['approved', 'Approved'], ['rejected', 'Rejected'], ['exported', 'Exported']]

const join = (a) => (Array.isArray(a) ? a.join(', ') : '')
const split = (s) => String(s || '').split(/[,;]/).map((x) => x.trim()).filter(Boolean)

function Draft({d, status, onDone, api, post}) {
  const e = d.entry || {}
  const [pos, setPos] = useState(e.pos || 'noun')
  const [linga, setLinga] = useState(e.linga || '')
  const langs = [...new Set([...Object.keys(e.translations || {}), 'en', 'hi', 'mr'])]
  const [tr, setTr] = useState(Object.fromEntries(langs.map((k) => [k, join((e.translations || {})[k])])))
  const [busy, setBusy] = useState(false)
  const [nl, setNl] = useState('')
  const [vy, setVy] = useState((e.vyakhya || []).map((v) => ({text: v.text || '', author: v.author || '', source: v.source || ''})))
  const [err, setErr] = useState('')
  const [raw, setRaw] = useState(false)
  const decide = async (action) => {
    setBusy(true); setErr('')
    try {
      const entry = action === 'approve' && status === 'pending'
        ? {pos, linga, vyakhya: vy, translations: Object.fromEntries(Object.entries(tr).map(([k, v]) => [k, split(v)]).filter(([, v]) => v.length))} : undefined
      await post('/api/decide', {id: d._id, action, entry})
      onDone(d._id)
    } catch (x) { setErr(x.message); setBusy(false) }
  }
  const editable = status === 'pending'
  return (
    <div className="card">
      <div><b style={{fontSize: '1.3em'}}>{d.lemma}</b> <small>{d.lemmaRoman}</small>{' '}
        <small>{d.kind === 'add' ? '· adds to an existing term' : '· new term'}{d.timesUsed ? ` · used ${d.timesUsed}×` : ''}{d.source && d.source !== 'auto-draft' ? ` · ${d.source}` : ''}</small></div>
      {(d.printed || d.subject || d.subOf) && <div><small className="muted">printed: <b>{d.printed || ''}</b>{d.subOf ? ` · under ${d.subOf}` : ''}{d.subject ? ` · ${d.subject}` : ''}</small></div>}
      {(d.contexts || []).map((c, i) => <div key={i}><small>{c.cite}: {c.text}</small></div>)}
      <div style={{margin: '8px 0'}}>
        {editable ? (
          <>
            <select value={pos} onChange={(x) => setPos(x.target.value)}>{POS.map((p) => <option key={p}>{p}</option>)}</select>{' '}
            <select value={linga} onChange={(x) => setLinga(x.target.value)}>{LINGA.map((l) => <option key={l} value={l}>{l || '(no gender)'}</option>)}</select>
          </>
        ) : <small>{e.pos || ''} {e.linga || ''}</small>}
      </div>
      {(e.senses || []).map((s, i) => (
        <div key={i}><small><b>Sense {i + 1}</b> {s.artha || ''} {s.domain ? `(${s.domain})` : ''} {s.source ? `· ${s.source}` : ''} {Object.entries(s.translations || {}).map(([k, v]) => `${LANG[k] || k}: ${join(v)}`).join(' | ')}</small></div>
      ))}
      {(e.dhatu || []).length > 0 && <div><small><b>Dhatu</b> {e.dhatu.map((x) => `${x.root}${x.gana ? ` (${x.gana})` : ''}`).join(', ')}</small></div>}
      {e.vyutpatti && <div><small><b>Vyutpatti</b> {e.vyutpatti}</small></div>}
      {editable ? (
        <div>
          {vy.map((v, i) => (
            <div key={i} style={{margin: '6px 0'}}>
              <small><b>Explanation {i + 1}</b></small>{' '}
              <input style={{width: '30%'}} value={v.author} onChange={(x) => setVy(vy.map((y, j) => (j === i ? {...y, author: x.target.value} : y)))} placeholder="who says it (e.g. हेमाद्रि)" />{' '}
              <button type="button" className="alt" onClick={() => setVy(vy.filter((_, j) => j !== i))}>remove</button>
              <textarea rows={3} style={{width: '95%', display: 'block'}} value={v.text} onChange={(x) => setVy(vy.map((y, j) => (j === i ? {...y, text: x.target.value} : y)))} />
            </div>
          ))}
          <button type="button" className="alt" onClick={() => setVy([...vy, {text: '', author: '', source: ''}])}>+ add explanation</button>
        </div>
      ) : (e.vyakhya || []).map((v, i) => <div key={i}><small><b>Explanation</b> {v.author ? `[${v.author}] ` : ''}{v.text}</small></div>)}
      {(e.synonyms || []).length > 0 && <div><small><b>Synonyms</b> {e.synonyms.map((s) => s.word).join(', ')}</small></div>}
      {(e.references || []).length > 0 && <div><small><b>References</b> {e.references.map((r) => `${r.work || ''} ${r.citation || ''}`).join('; ')}</small></div>}
      {e.note && <div><small><i>{e.note}</i></small></div>}
      {(d.rawText || []).length > 0 && (
        <div><small><a href="#" onClick={(x) => { x.preventDefault(); setRaw(!raw) }}>{raw ? 'Hide' : 'Show'} the printed text read from the book</a></small>
          {raw && d.rawText.map((r, i) => <div key={i}><small>p. {r.page}: {r.text}</small></div>)}</div>
      )}
      <div style={{margin: '8px 0'}}>
        {editable && Object.keys(tr).map((k) => (
          <div key={k}><small>{LANG[k] || k}</small>{' '}
            <input style={{width: '70%'}} value={tr[k] ?? ''} onChange={(x) => setTr({...tr, [k]: x.target.value})} placeholder="meanings, comma separated" /></div>
        ))}
        {editable && (
          <div><input style={{width: 150}} value={nl} onChange={(x) => setNl(x.target.value)} placeholder="+ language code, e.g. si" />{' '}
            <button type="button" className="alt" onClick={() => { const c = nl.trim().toLowerCase(); if (/^[a-z]{2,3}$/.test(c) && !(c in tr)) setTr({...tr, [c]: ''}); setNl('') }}>add language</button></div>
        )}
      </div>
      {err && <div className="tag-no">{err}</div>}
      <div>
        {status === 'pending' && <><button disabled={busy} onClick={() => decide('approve')}>✔ Approve</button>{' '}<button className="alt" disabled={busy} onClick={() => decide('reject')}>✖ Reject</button></>}
        {(status === 'approved' || status === 'rejected') && <button className="alt" disabled={busy} onClick={() => decide('reopen')}>Back to “To review”</button>}
        {d.reviewedBy && <small> {d.reviewedBy}{d.editedBy ? ' (edited)' : ''}</small>}
      </div>
    </div>
  )
}

export default function GlossaryReview({api, post}) {
  const [status, setStatus] = useState('pending')
  const [data, setData] = useState(null)
  const [err, setErr] = useState('')
  const load = (s) => { setData(null); setErr(''); api(`/api/list?status=${s}`).then(setData).catch((x) => setErr(x.message)) }
  useEffect(() => { load(status) }, [status])
  const done = (id) => setData((d) => d && {items: d.items.filter((x) => x._id !== id), counts: d.counts})
  return (
    <main className="one">
      <div className="card"><b>Glossary drafts for Koshalaya</b><br />
        <small>Written automatically from the words your verses use and from scanned koshas. Check the meanings, then approve. Approved drafts become a patch file for the glossary (GitHub Actions &gt; “Glossary” &gt; mode export).</small><br />
        {TABS.map(([k, label]) => <button key={k} className={'tab' + (status === k ? ' on' : '')} onClick={() => setStatus(k)}>{label}{data?.counts ? ` (${data.counts[k]})` : ''}</button>)}
      </div>
      {err && <div className="card">{err}</div>}
      {!data && !err && <div className="card">Loading…</div>}
      {data && !data.items.length && <div className="card">Nothing here.</div>}
      {data && data.items.map((d) => <Draft key={d._id} d={d} status={status} onDone={done} api={api} post={post} />)}
    </main>
  )
}
