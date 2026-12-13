#!/usr/bin/env python3
"""
patch_kosha_stop.py  (run in the samhitalay-automation repo root; --dry-run to only look)

Adds a "Stop" button to the "Add kosha" tab: a stopped kosha is not read any more (not by the schedule, not by the button) until you press
"Read more now" again. Progress and drafts are kept. Needs patch_kosha_dedupe.py applied in the koshalaya-automation repo for the stop to
take effect while a run is in progress (it ends at the next 20-page checkpoint).
Edits review-app/functions/api/kosha/[[path]].js and review-app/src/AddKosha.jsx. Safe to run twice. Backups: <file>.bak
"""
import shutil
import sys
from pathlib import Path

FN = "review-app/functions/api/kosha/[[path]].js"
UI = "review-app/src/AddKosha.jsx"

FN_ANCHOR = "    if (path === '/api/kosha/continue') {"
FN_NEW = """    if (path === '/api/kosha/stop') {
      const slug = clean(b.slug, 80)
      const d = await query(env, '*[_type == "koshaJob" && slug == $s][0]{_id}', {s: slug})
      if (!d) return json({error: 'Kosha not found'}, 404)
      await mutate(env, [{patch: {id: d._id, set: {status: 'stopped', message: `Stopped by ${data.reviewer || 'a reviewer'}. Press "Read more now" to continue.`, updatedAt: new Date().toISOString()}}}])
      return json({ok: true})
    }
"""
UI_EDITS = [
    ("const STATUS = {queued: 'Waiting to start', reading: 'Reading pages', drafts_ready: 'Drafts ready to review', error: 'Problem'}",
     "const STATUS = {queued: 'Waiting to start', reading: 'Reading pages', drafts_ready: 'Drafts ready to review', error: 'Problem', stopped: 'Stopped'}"),
    ("  const again = async (slug) => {",
     "  const stop = async (slug) => { if (!window.confirm('Stop reading this kosha? The progress and the drafts so far are kept.')) return; try { await post('/api/kosha/stop', {slug}); setTimeout(load, 2000) } catch (x) { setErr(x.message) } }\n  const again = async (slug) => {"),
    ("{(j.status === 'reading' || j.status === 'error' || j.status === 'queued') && <button type=\"button\" className=\"alt\" onClick={() => again(j.slug)}>Read more now</button>}",
     "{(j.status === 'reading' || j.status === 'error' || j.status === 'queued' || j.status === 'stopped') && <button type=\"button\" className=\"alt\" onClick={() => again(j.slug)}>Read more now</button>}{' '}\n            {(j.status === 'reading' || j.status === 'queued') && <button type=\"button\" className=\"alt\" onClick={() => stop(j.slug)}>Stop</button>}"),
]


def patch(rel, edits, marker, dry):
    p = Path(rel)
    if not p.exists():
        print(f"{rel}: not found (run in the samhitalay-automation repo root)")
        return
    raw = p.read_text(encoding="utf-8")
    nl = "\r\n" if "\r\n" in raw else "\n"
    t = raw.replace("\r\n", "\n")
    if marker in t:
        print(f"{rel}: already patched")
        return
    for old, _ in edits:
        if t.count(old) != 1:
            print(f"{rel}: SKIPPED, expected text not found exactly once: {old[:50]!r}")
            return
    for old, new in edits:
        t = t.replace(old, new)
    if not dry:
        shutil.copyfile(p, str(p) + ".bak")
        p.write_text(t.replace("\n", nl), encoding="utf-8", newline="")
    print(f"{rel}: {'would patch' if dry else 'patched'}")


if __name__ == "__main__":
    dry = "--dry-run" in sys.argv
    patch(FN, [(FN_ANCHOR, FN_NEW + FN_ANCHOR)], "/api/kosha/stop", dry)
    patch(UI, UI_EDITS, "stopped: 'Stopped'", dry)
