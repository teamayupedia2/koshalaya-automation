#!/usr/bin/env python3
"""
apply_pause_gender.py  -  adds to the Samhitalaya review site + Koshalaya importer:

  1. Pause / Stop / Resume buttons in the "Add kosha" tab (My koshas)
  2. A "Gender" filter in the Glossary tab (also used by "Approve all / Reject all in this list")
  3. Importer fix: a Pause/Stop pressed while a run is waiting is no longer overwritten with "reading",
     and Pause/Stop is checked before every page (not only every 20 pages)

Files touched
  SITE repo  (samhitalay-automation):
      review-app/functions/api/kosha/[[path]].js     new /api/kosha/pause, Resume text
      review-app/functions/api/gloss/[[path]].js     "linga" filter (list + bulk filter)
      review-app/src/AddKosha.jsx                    Pause / Stop / Resume / Try again buttons
      review-app/src/GlossaryReview.jsx              Gender dropdown
  KOSHA repo (koshalaya-automation):
      job/kosha_pages.py                             pause/stop checks

USAGE (run from anywhere)
  Preview only, nothing is written (prints a diff):
      python apply_pause_gender.py --site C:\\path\\samhitalay-automation --kosha C:\\path\\koshalaya-automation --dry
  Apply (a backup of every touched file is kept in <repo>/.pgf_backup/<timestamp>/):
      python apply_pause_gender.py --site ... --kosha ...
  Undo the last apply (restores the backups):
      python apply_pause_gender.py --site ... --kosha ... --undo
  Preview the undo:
      python apply_pause_gender.py --site ... --kosha ... --undo --dry

  Either --site or --kosha may be left out to touch only one repo.
  Safe to run twice: a file whose change is already in place is skipped ("already applied").
  All-or-nothing per repo: if any expected text is not found, NOTHING is written in that repo.
"""
import argparse, difflib, json, shutil, sys, time
from pathlib import Path

BACKUP_DIR = ".pgf_backup"

# ------------------------------------------------------------------------------------------------
# The edits. Each file: list of (old, new). `old` must occur exactly once in the original file.
# ------------------------------------------------------------------------------------------------

SITE = {}
KOSHA = {}

# ---- 1. kosha API: /api/kosha/pause + Resume wording --------------------------------------------
SITE["review-app/functions/api/kosha/[[path]].js"] = [
    (r"""    if (path === '/api/kosha/hide') {""",
     r"""    if (path === '/api/kosha/pause') {                                     // like Stop, but the book is only put on hold: press Resume to go on
      const slug = clean(b.slug, 80)
      const d = await query(env, '*[_type == "koshaJob" && slug == $s][0]{_id, status}', {s: slug})
      if (!d) return json({error: 'Kosha not found'}, 404)
      if (d.status !== 'reading' && d.status !== 'queued') return json({error: 'Only a book that is reading or waiting can be paused.'}, 409)
      await mutate(env, [{patch: {id: d._id, set: {status: 'paused', message: `Paused by ${data.reviewer || 'a reviewer'}. Press "Resume" to continue.`, updatedAt: new Date().toISOString()}}}])
      return json({ok: true})
    }
    if (path === '/api/kosha/hide') {"""),
    (r"""Press "Read more now" to continue.`, updatedAt""",
     r"""Press "Resume" to continue.`, updatedAt"""),
]

# ---- 2. gloss API: gender filter ----------------------------------------------------------------
SITE["review-app/functions/api/gloss/[[path]].js"] = [
    (r"""  return {conds, params}
}
const chunk""",
     r"""  const linga = sp.get('linga')                                          // 'none' = no gender set yet
  if (linga === 'none') conds.push('(!defined(entry.linga) || entry.linga == "")')
  else if (linga && LINGA.includes(linga)) { conds.push('entry.linga == $linga'); params.linga = linga }
  return {conds, params}
}
const chunk"""),
    (r"""agent: f.agent || ''})""",
     r"""agent: f.agent || '', linga: f.linga || ''})"""),
]

# ---- 3. AddKosha.jsx: buttons -------------------------------------------------------------------
SITE["review-app/src/AddKosha.jsx"] = [
    (r"""stopped: 'Stopped'}""",
     r"""stopped: 'Stopped', paused: 'Paused'}"""),
    (r"""  const hide = async (slug, hidden)""",
     r"""  const pause = async (slug) => { try { await post('/api/kosha/pause', {slug}); setTimeout(load, 2000) } catch (x) { setErr(x.message) } }
  const hide = async (slug, hidden)"""),
    (r"""'Stop reading this kosha? The progress and the drafts so far are kept.'""",
     r"""'Stop reading this kosha? The progress and the drafts so far are kept, and you can Resume later.'"""),
    (r"""            {(j.status === 'reading' || j.status === 'error' || j.status === 'queued' || j.status === 'stopped') && <button type="button" className="alt" onClick={() => again(j.slug)}>Read more now</button>}{' '}
            {(j.status === 'reading' || j.status === 'queued') && <button type="button" className="alt" onClick={() => stop(j.slug)}>Stop</button>}
            {(j.status === 'stopped' || j.status === 'error' || j.status === 'drafts_ready') && <button""",
     r"""            {(j.status === 'reading' || j.status === 'queued') && <button type="button" className="alt" onClick={() => again(j.slug)}>Read more now</button>}{' '}
            {(j.status === 'paused' || j.status === 'stopped') && <button type="button" onClick={() => again(j.slug)}>▶ Resume</button>}
            {j.status === 'error' && <button type="button" className="alt" onClick={() => again(j.slug)}>Try again</button>}{' '}
            {(j.status === 'reading' || j.status === 'queued') && <button type="button" className="alt" onClick={() => pause(j.slug)}>⏸ Pause</button>}{' '}
            {(j.status === 'reading' || j.status === 'queued' || j.status === 'paused') && <button type="button" className="alt" onClick={() => stop(j.slug)}>⏹ Stop</button>}
            {(j.status === 'paused' || j.status === 'stopped' || j.status === 'error' || j.status === 'drafts_ready') && <button"""),
]

# ---- 4. GlossaryReview.jsx: gender dropdown -----------------------------------------------------
SITE["review-app/src/GlossaryReview.jsx"] = [
    (r"""  const [pos, setPos] = useState('')
  const [limit""",
     r"""  const [pos, setPos] = useState('')
  const [linga, setLinga] = useState('')   // '' any | 'none' no gender set | masculine / feminine / neuter / any
  const [limit"""),
    (r"""${pos ? `&pos=${pos}` : ''}`""",
     r"""${pos ? `&pos=${pos}` : ''}${linga ? `&linga=${linga}` : ''}`"""),
    (r"""[status, agent, q, kosha, kind, pos, limit]""",
     r"""[status, agent, q, kosha, kind, pos, linga, limit]"""),
    (r"""[kosha && koshaName(kosha), kind, pos, agent]""",
     r"""[kosha && koshaName(kosha), kind, pos, linga && `gender: ${linga}`, agent]"""),
    (r"""filter: {kosha, kind, pos, agent, q}""",
     r"""filter: {kosha, kind, pos, linga, agent, q}"""),
    (r"""<select value={limit} onChange""",
     r"""<select value={linga} onChange={(x) => setLinga(x.target.value)}><option value="">Any gender</option><option value="none">No gender yet</option>{LINGA.filter(Boolean).map((l) => <option key={l} value={l}>{l}</option>)}</select>{' '}
          <select value={limit} onChange"""),
    (r"""{(kosha || kind || pos) && <> <button className="alt" onClick={() => { setKosha(''); setKind(''); setPos('') }}>""",
     r"""{(kosha || kind || pos || linga) && <> <button className="alt" onClick={() => { setKosha(''); setKind(''); setPos(''); setLinga('') }}>"""),
]

# ---- 5. importer: Pause/Stop honoured ------------------------------------------------------------
KOSHA["job/kosha_pages.py"] = [
    (r'''def report(prof, unset=None, **fields):''',
     r'''def _halted(kosh, prof):
    """'paused' / 'stopped' when a reviewer pressed Pause / Stop on the website (else ''). Never raises."""
    try:
        cur = kosh.query('*[_id == $id][0].status', {"id": prof["_job"]})
    except Exception:
        return ""
    return cur if cur in ("paused", "stopped") else ""


def report(prof, unset=None, **fields):'''),
    (r'''    report(prof, status="reading", message="Reading pages", pagesTotal=total, pagesRead=nxt - first)
    lk = kz.Lookup(kosh)''',
     r'''    if _halted(kosh, prof):                              # paused / stopped while this run was waiting to start: do not flip it back to "reading"
        print(f"{prof['_name']}: {_halted(kosh, prof)} on the website, nothing to do in this run")
        return
    report(prof, status="reading", message="Reading pages", pagesTotal=total, pagesRead=nxt - first)
    lk = kz.Lookup(kosh)'''),
    (r'''done_to, ai_used, stopped, run_docs, n = nxt - 1, 0, "", [], nxt''',
     r'''done_to, ai_used, stopped, run_docs, n = nxt - 1, 0, "", [], nxt
    halt = ""'''),
    (r'''                ai_used += 1
                try:
                    data = ai_page(p)''',
     r'''                halt = _halted(kosh, prof)                   # Pause / Stop pressed on the website: end the run before the next page
                if halt:
                    stopped = f"{halt} by a reviewer"
                    break
                ai_used += 1
                try:
                    data = ai_page(p)'''),
    (r'''        cur = kosh.query('*[_id == $id][0].status', {"id": prof["_job"]})
        if cur == "stopped":                                  # stopped on the website: keep the progress, end the run
            fields["status"] = "stopped"
            fields["message"] = f"Stopped after page {done_to}; progress and drafts so far are kept. Press Read more now to continue."
            stopped = "stopped by a reviewer"''',
     r'''        cur = halt or _halted(kosh, prof)
        if cur:                                               # paused / stopped on the website: keep the progress, end the run
            halt = cur
            fields["status"] = cur
            fields["message"] = f"{cur.capitalize()} after page {done_to}; progress and drafts so far are kept. Press Resume to continue."
            stopped = f"{cur} by a reviewer"'''),
    (r'''        report(prof, status="reading", message=f"Stopped before the first page: {stopped}. The next run continues.")''',
     r'''        if halt:
            report(prof, status=halt, message=f"{halt.capitalize()} before the first page; progress is kept. Press Resume to continue.")
        else:
            report(prof, status="reading", message=f"Stopped before the first page: {stopped}. The next run continues.")'''),
]


# ------------------------------------------------------------------------------------------------
# machinery
# ------------------------------------------------------------------------------------------------
def read(p):
    return p.read_bytes().decode("utf-8")


def write(p, s):
    p.write_bytes(s.encode("utf-8"))


def plan_repo(root, edits):
    """-> (changes, problems).  changes = [(relpath, old_text, new_text)] only for files that really change."""
    changes, problems = [], []
    for rel, pairs in edits.items():
        p = root / rel
        if not p.exists():
            problems.append(f"missing file: {rel}")
            continue
        text = read(p)
        nl = "\r\n" if "\r\n" in text else "\n"              # keep the file's own line endings
        cur = text.replace("\r\n", "\n")
        done = todo = 0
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
    d = difflib.unified_diff(a.splitlines(), b.splitlines(), f"a/{rel}", f"b/{rel}", lineterm="", n=2)
    print("\n".join(d))


def do_apply(root, edits, dry, label):
    print(f"\n== {label}: {root}")
    changes, problems = plan_repo(root, edits)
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
    stamp = time.strftime("%Y%m%d-%H%M%S")
    bdir = root / BACKUP_DIR / stamp
    for rel, a, b in changes:                                  # backups first
        dst = bdir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / rel, dst)
    (bdir / "manifest.json").write_text(json.dumps({"files": [c[0] for c in changes]}, indent=1), encoding="utf-8")
    for rel, a, b in changes:
        write(root / rel, b)
    print(f"  done. Backup: {bdir}   (undo with --undo)")
    return True


def do_undo(root, edits, dry, label):
    print(f"\n== {label} (undo): {root}")
    base = root / BACKUP_DIR
    runs = sorted([d for d in base.iterdir() if (d / "manifest.json").exists()]) if base.exists() else []
    if not runs:
        print("  no backup found, nothing to undo")
        return True
    last = runs[-1]
    files = json.loads((last / "manifest.json").read_text(encoding="utf-8"))["files"]
    for rel in files:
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
        shutil.move(str(last), str(last) + ".undone")          # so the next --undo goes one step further back
        print(f"  backup folder renamed to {last.name}.undone")
    return True


def main():
    ap = argparse.ArgumentParser(description="Pause/Stop/Resume buttons + gender filter (patch, dry-run, undo)")
    ap.add_argument("--site", help="folder of the samhitalay-automation repo (contains review-app/)")
    ap.add_argument("--kosha", help="folder of the koshalaya-automation repo (contains job/kosha_pages.py)")
    ap.add_argument("--dry", action="store_true", help="show what would happen, write nothing")
    ap.add_argument("--undo", action="store_true", help="restore the files from the last backup")
    a = ap.parse_args()
    if not (a.site or a.kosha):
        ap.error("give --site and/or --kosha")
    fn = do_undo if a.undo else do_apply
    ok = True
    if a.site:
        ok &= fn(Path(a.site), SITE, a.dry, "SITE")
    if a.kosha:
        ok &= fn(Path(a.kosha), KOSHA, a.dry, "KOSHA")
    if a.dry:
        print("\n(dry run: nothing was written)")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
