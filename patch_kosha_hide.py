#!/usr/bin/env python3
"""
patch_kosha_hide.py   (run it in the root of EACH repo: samhitalay-automation AND koshalaya-automation; --dry-run to only look)

Adds a "Hide drafts" switch to every kosha on the "Add kosha" tab.
  switch ON : all drafts of that book (to review / approved / rejected; not the already exported ones) get hidden=true in Sanity.
              They disappear from the Glossary tab and from its counts, and the glossary export skips them.
              New drafts the importer writes later for that book are hidden too.
  switch OFF: the flag is removed and the drafts are back. Nothing is deleted.
Files (whichever exist in the repo you run it in; safe to run twice; backup <file>.bak):
  samhitalay: review-app/functions/api/kosha/[[path]].js, review-app/src/AddKosha.jsx, review-app/functions/api/gloss/[[path]].js
  koshalaya : job/kosha_pages.py, job/glossary_ai_daily.py
"""
import shutil, sys
from pathlib import Path

DRY = "--dry-run" in sys.argv

FN = "review-app/functions/api/kosha/[[path]].js"
FN_HIDE = """    if (path === '/api/kosha/hide') {
      const slug = clean(b.slug, 80), hide = b.hidden !== false
      const d = await query(env, '*[_type == "koshaJob" && slug == $s][0]{_id}', {s: slug})
      if (!d) return json({error: 'Kosha not found'}, 404)
      const op = hide ? {set: {hidden: true, hiddenBy: data.reviewer || '', hiddenAt: new Date().toISOString()}} : {unset: ['hidden', 'hiddenBy', 'hiddenAt']}
      await mutate(env, [{patch: {id: d._id, ...op}}, {patch: {query: '*[_type == "glossaryDraft" && kosha == $k && status != "exported"]', params: {k: slug}, ...op}}])
      return json({ok: true})
    }
"""
FN_EDITS = [
    ("    if (path === '/api/kosha/continue') {", FN_HIDE + "    if (path === '/api/kosha/continue') {", 1),
    ("_id, name, slug, url, status, message,", "_id, name, slug, url, status, hidden, message,", 1),
]

UI = "review-app/src/AddKosha.jsx"
UI_SWITCH = """{j.url && <small><a href={j.url} target="_blank" rel="noreferrer">open the book</a></small>}{' '}
            <label style={{display: 'inline-flex', alignItems: 'center', gap: 4, margin: '0 6px', cursor: 'pointer'}} title="Hidden drafts are not shown in the Glossary tab and are not exported. Nothing is deleted; switch off to get them back.">
              <input type="checkbox" style={{width: 'auto', margin: 0}} checked={!!j.hidden} onChange={(e) => hide(j.slug, e.target.checked)} /><small>Hide drafts</small>
            </label>{j.hidden && <small className="muted"> drafts hidden: not in Glossary, not exported </small>}"""
UI_EDITS = [
    ("  const again = async (slug) => {",
     "  const hide = async (slug, hidden) => { try { await post('/api/kosha/hide', {slug, hidden}); setTimeout(load, 1500) } catch (x) { setErr(x.message) } }\n  const again = async (slug) => {", 1),
    ("""{j.url && <small><a href={j.url} target="_blank" rel="noreferrer">open the book</a></small>}{' '}""", UI_SWITCH, 1),
]

GL = "review-app/functions/api/gloss/[[path]].js"
GL_EDITS = [
    ('*[_type == "glossaryDraft" && status == $s] | order(', '*[_type == "glossaryDraft" && hidden != true && status == $s] | order(', 1),
    ('count(*[_type == "glossaryDraft" && status == "', 'count(*[_type == "glossaryDraft" && hidden != true && status == "', 4),
]

KP = "job/kosha_pages.py"
KP_EDITS = [
    ('        if docs:\n            kosh.mutate([{"createIfNotExists": d} for d in docs])',
     '        if docs:\n            if kosh.query(\'*[_id == $id][0].hidden\', {"id": prof["_job"]}):   # drafts of this kosha are hidden on the website\n'
     '                for d in docs:\n                    d["hidden"] = True\n            kosh.mutate([{"createIfNotExists": d} for d in docs])', 1),
]

GA = "job/glossary_ai_daily.py"
GA_EDITS = [
    ('*[_type == "glossaryDraft" && status == "approved"] | order(lemma asc)', '*[_type == "glossaryDraft" && status == "approved" && hidden != true] | order(lemma asc)', 1),
]


def patch(rel, edits, marker):
    p = Path(rel)
    if not p.exists():
        return
    raw = p.read_text(encoding="utf-8")
    nl = "\r\n" if "\r\n" in raw else "\n"
    t = raw.replace("\r\n", "\n")
    if marker in t:
        print(f"{rel}: already patched")
        return
    for old, new, n in edits:
        if t.count(old) != n:
            print(f"{rel}: SKIPPED, expected text found {t.count(old)}x instead of {n}x: {old[:60]!r}")
            return
    for old, new, n in edits:
        t = t.replace(old, new)
    if not DRY:
        shutil.copyfile(p, str(p) + ".bak")
        p.write_text(t.replace("\n", nl), encoding="utf-8", newline="")
    print(f"{rel}: {'would patch' if DRY else 'patched'}")


if __name__ == "__main__":
    if not any(Path(x).exists() for x in (FN, UI, GL, KP, GA)):
        sys.exit("Run this in the root of the samhitalay-automation or koshalaya-automation repo.")
    patch(FN, FN_EDITS, "/api/kosha/hide")
    patch(UI, UI_EDITS, "Hide drafts")
    patch(GL, GL_EDITS, "hidden != true")
    patch(KP, KP_EDITS, "d[\"hidden\"] = True")
    patch(GA, GA_EDITS, "hidden != true")
