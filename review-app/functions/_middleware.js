// Everything (pages and /api) needs a user from the Cloudflare variable REVIEW_USERS, e.g.  alice:pass1,bob:pass2
// (letters/digits only, no spaces, no commas inside passwords). The browser shows its own sign-in box; the user name is saved
// as the reviewer of each decision.
const parseUsers = (s) => new Map(String(s || '').split(',').map((x) => x.trim()).filter((x) => x.includes(':')).map((x) => {
  const i = x.indexOf(':')
  return [x.slice(0, i), x.slice(i + 1)]
}))
const same = (a, b) => {
  if (a.length !== b.length) return false
  let d = 0
  for (let i = 0; i < a.length; i++) d |= a.charCodeAt(i) ^ b.charCodeAt(i)
  return d === 0
}

export async function onRequest({request, env, next, data}) {
  const users = parseUsers(env.REVIEW_USERS)
  if (!users.size) {
    return new Response('Setup problem: REVIEW_USERS is not set (Cloudflare Pages > Settings > Variables and secrets). Example: alice:pass1,bob:pass2', {status: 500})
  }
  let user = ''
  const h = request.headers.get('Authorization') || ''
  if (h.startsWith('Basic ')) {
    try {
      const raw = new TextDecoder().decode(Uint8Array.from(atob(h.slice(6)), (c) => c.charCodeAt(0)))
      const i = raw.indexOf(':')
      const u = raw.slice(0, i), p = raw.slice(i + 1)
      if (i > 0 && users.has(u) && same(users.get(u), p)) user = u
    } catch (e) { user = '' }
  }
  if (!user) return new Response('Please sign in', {status: 401, headers: {'WWW-Authenticate': 'Basic realm="Koshalaya review", charset="UTF-8"'}})
  data.reviewer = user
  if (request.method !== 'GET' && request.method !== 'HEAD') {          // block cross-site writes
    const origin = request.headers.get('Origin')
    if (origin && origin !== new URL(request.url).origin) return new Response('Bad origin', {status: 403})
  }
  return next()
}
