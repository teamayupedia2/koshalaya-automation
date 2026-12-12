import {useEffect, useState} from 'react'
import GlossaryReview from './GlossaryReview.jsx'

const api = async (path, opts) => {
  const r = await fetch(path, opts)
  const j = await r.json().catch(() => ({}))
  if (r.status === 401) { location.reload(); throw new Error('Signed out') }
  if (!r.ok) throw new Error(j.error || r.statusText)
  return j
}
const post = (path, body) => api(path, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body || {})})

export default function App() {
  const [me, setMe] = useState('')
  useEffect(() => { api('/api/me').then((r) => setMe(r.user)).catch(() => {}) }, [])
  return (
    <>
      <nav className="nav"><b>Koshalaya · glossary review</b><small>{me}</small></nav>
      <GlossaryReview api={api} post={post} />
    </>
  )
}
