#!/usr/bin/env python3
"""
patch_kosha_vyakhya.py   (run in BOTH repos, after the other three patches; --dry-run to only look)

koshalaya-automation  (job/kosha_pages.py):
  An entry's explanation is no longer one block. The AI now returns one item per AUTHORITY the passage is attributed to
  (the book's own wording, "इति वैजयन्ती", "इति हेमाद्रिः", "इति चन्द्रनन्दनः" ...). Each becomes its own vyakhya item with that authority as `author`
  (the book's own wording keeps the compiler as author). Pages read before this keep their single combined explanation.
samhitalay-automation (review-app):
  In the Glossary tab the explanations can now be edited while a draft is "To review": change the text or the author, remove one, add one.
  Editing the meanings of a new term now also updates its (single) sense, so the sense line and the boxes agree.
Safe to run twice. Backup: <file>.bak
"""
import shutil, sys
from pathlib import Path

DRY = "--dry-run" in sys.argv

KP = "job/kosha_pages.py"
KP_EDITS = [
    (r'''        "  \"explanation\": the Sanskrit explanation / quotation text of the entry, as printed, or \"\",\n"''',
     r'''        "  \"explanations\": [{\"author\": the authority this passage is attributed to, in Devanagari as printed (like वैजयन्ती, हेमाद्रि, चन्द्रनन्दन; usually written "''' + "\n"
     r'''        "'इति X' after the passage), or \"\" for the book's own wording; \"text\": the passage exactly as printed, without the 'इति X' ending}]  "''' + "\n"
     r'''        "(one item per authority, in printed order),\n"''', 1),
    ('                for k in ("refs", "synonyms", "glosses"):', '                for k in ("refs", "synonyms", "glosses", "explanations"):', 1),
    ('''            ex = " ".join(str(e.get("explanation") or "").split())
            if ex:
                vy.append({"text": ex[:3000], "author": prof.get("credit", ""), "source": src})''',
     '''            exs = [(" ".join(str(x.get("text") or "").split()), " ".join(str(x.get("author") or "").split()))
                   for x in (e.get("explanations") or []) if isinstance(x, dict)]
            exs = [(t, au) for t, au in exs if t]
            if not exs:                                      # a page read before 'explanations' existed
                ex = " ".join(str(e.get("explanation") or "").split())
                exs = [(ex, "")] if ex else []
            for t, au in exs:
                vy.append({"text": t[:3000], "author": au[:80] or prof.get("credit", ""), "source": src})''', 1),
]

API = "review-app/functions/api/gloss/[[path]].js"
API_EDITS = [
    ("          if (JSON.stringify(tr) !== JSON.stringify(d.entry?.translations || {})) { set['entry.translations'] = tr; changed = true }",
     "          if (JSON.stringify(tr) !== JSON.stringify(d.entry?.translations || {})) {\n"
     "            set['entry.translations'] = tr\n"
     "            if (d.entry?.translations && d.entry?.senses?.length === 1) set['entry.senses[0].translations'] = tr\n"
     "            changed = true\n"
     "          }", 1),
    ("        if (changed) set.editedBy = data.reviewer",
     "        if (Array.isArray(e.vyakhya)) {\n"
     "          const norm = (v) => ({text: String(v?.text || '').trim().slice(0, 3000), author: String(v?.author || '').trim().slice(0, 80), source: String(v?.source || '').trim().slice(0, 200)})\n"
     "          const vy = e.vyakhya.slice(0, 15).map(norm).filter((v) => v.text)\n"
     "          if (JSON.stringify(vy) !== JSON.stringify((d.entry?.vyakhya || []).map(norm))) { set['entry.vyakhya'] = vy; changed = true }\n"
     "        }\n"
     "        if (changed) set.editedBy = data.reviewer", 1),
]

UI = "review-app/src/GlossaryReview.jsx"
UI_EDITS = [
    ("  const [busy, setBusy] = useState(false)\n",
     "  const [busy, setBusy] = useState(false)\n"
     "  const [vy, setVy] = useState((e.vyakhya || []).map((v) => ({text: v.text || '', author: v.author || '', source: v.source || ''})))\n", 1),
    ("? {pos, linga, translations: Object.fromEntries(Object.entries(tr).map(([k, v]) => [k, split(v)]).filter(([, v]) => v.length))} : undefined",
     "? {pos, linga, vyakhya: vy, translations: Object.fromEntries(Object.entries(tr).map(([k, v]) => [k, split(v)]).filter(([, v]) => v.length))} : undefined", 1),
    ("      {(e.vyakhya || []).map((v, i) => <div key={i}><small><b>Explanation</b> {v.text}</small></div>)}",
     "      {editable ? (\n"
     "        <div>\n"
     "          {vy.map((v, i) => (\n"
     "            <div key={i} style={{margin: '6px 0'}}>\n"
     "              <small><b>Explanation {i + 1}</b></small>{' '}\n"
     "              <input style={{width: '30%'}} value={v.author} onChange={(x) => setVy(vy.map((y, j) => (j === i ? {...y, author: x.target.value} : y)))} placeholder=\"who says it (e.g. हेमाद्रि)\" />{' '}\n"
     "              <button type=\"button\" className=\"alt\" onClick={() => setVy(vy.filter((_, j) => j !== i))}>remove</button>\n"
     "              <textarea rows={3} style={{width: '95%', display: 'block'}} value={v.text} onChange={(x) => setVy(vy.map((y, j) => (j === i ? {...y, text: x.target.value} : y)))} />\n"
     "            </div>\n"
     "          ))}\n"
     "          <button type=\"button\" className=\"alt\" onClick={() => setVy([...vy, {text: '', author: '', source: ''}])}>+ add explanation</button>\n"
     "        </div>\n"
     "      ) : (e.vyakhya || []).map((v, i) => <div key={i}><small><b>Explanation</b> {v.author ? `[${v.author}] ` : ''}{v.text}</small></div>)}", 1),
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
            print(f"{rel}: SKIPPED, expected text found {t.count(old)}x instead of {n}x: {old[:70]!r}")
            return
    for old, new, n in edits:
        t = t.replace(old, new)
    if not DRY:
        shutil.copyfile(p, str(p) + ".bak")
        p.write_text(t.replace("\n", nl), encoding="utf-8", newline="")
    print(f"{rel}: {'would patch' if DRY else 'patched'}")


if __name__ == "__main__":
    if not any(Path(x).exists() for x in (KP, API, UI)):
        sys.exit("Run this in the root of the koshalaya-automation or samhitalay-automation repo.")
    patch(KP, KP_EDITS, '"explanations"')
    patch(API, API_EDITS, "entry.vyakhya")
    patch(UI, UI_EDITS, "setVy")
