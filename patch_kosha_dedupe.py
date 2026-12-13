#!/usr/bin/env python3
"""
patch_kosha_dedupe.py  (run in the koshalaya-automation repo root; --dry-run to only look)

Fixes in job/kosha_pages.py:
  1. The same BOOK is never read twice in one run: a kosha added on the website and a profile in kosha/ that point to the same archive.org book
     are one job (the profile with its abbreviations wins).
  2. A kosha that comes from a profile file keeps its layout / abbreviations in its job record, so "Read more now" on the website reads it as well
     as the scheduled run does (before, those were lost on the second run).
  3. A kosha set to "Stopped" on the website really stops at the next 20-page checkpoint (progress up to there is kept).
Safe to run twice. Backup: job/kosha_pages.py.bak
"""
import re
import shutil
import sys
from pathlib import Path

JOB_FIELDS_OLD = "JOB_FIELDS = ('{_id, name, slug, url, workCode, credit, layout, pdfFirst, pdfLast, status, '\n              '\"langAbbr\": langAbbr[]{label, lang}, \"refAbbr\": refAbbr[]{label, meaning}}')"
JOB_FIELDS_NEW = ("JOB_FIELDS = ('{_id, name, slug, url, workCode, credit, layout, pdfFirst, pdfLast, status, '\n"
                  "              '\"langAbbr\": langAbbr[]{label, lang}, \"refAbbr\": refAbbr[]{label, meaning}, \"gramAbbr\": gramAbbr[]{label, pos, linga}}')")
GRAM_OLD = "            \"gram_abbreviations\": {},\n            \"reference_abbreviations\": {a[\"label\"]: a[\"meaning\"] for a in d.get(\"refAbbr\") or [] if a.get(\"label\") and a.get(\"meaning\")}}"
GRAM_NEW = ("            \"gram_abbreviations\": {a[\"label\"]: {k: a[k] for k in (\"pos\", \"linga\") if a.get(k)} for a in d.get(\"gramAbbr\") or [] if a.get(\"label\")},\n"
            "            \"reference_abbreviations\": {a[\"label\"]: a[\"meaning\"] for a in d.get(\"refAbbr\") or [] if a.get(\"label\") and a.get(\"meaning\")}}")

ENSURE_NEW = '''def ensure_job(prof, r):
    """Koshas that come from a profile file / link get a koshaJob document too, so their progress is kept in Koshalaya."""
    if prof.get("_job"):
        return
    jid = f"koshaJob-{prof['id']}"
    prof["_job"] = jid
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    keep = {"layout": prof.get("layout") or "", "workCode": prof.get("work_code") or "", "credit": prof.get("credit") or "",
            "langAbbr": [{"label": k, "lang": v} for k, v in prof["language_abbreviations"].items()],
            "refAbbr": [{"label": k, "meaning": v} for k, v in prof["reference_abbreviations"].items()],
            "gramAbbr": [dict({"label": k}, **{x: y for x, y in v.items() if x in ("pos", "linga")}) for k, v in prof["gram_abbreviations"].items()]}
    kz.koshalaya().mutate([
        {"createIfNotExists": {"_id": jid, "_type": "koshaJob", "slug": prof["id"], "name": prof.get("name") or prof["id"],
                               "url": prof.get("url") or prof.get("pdf_url") or "", "pdfFirst": r[0], "pdfLast": r[1],
                               "status": "queued", "requestedBy": "repository profile", "requestedAt": now, "updatedAt": now}},
        {"patch": {"id": jid, "set": keep}}])   # also refreshes the abbreviations when the profile file is edited


'''

BOOK_KEY = '''def book_key(prof):
    """Same book = same archive.org item (or the same link)."""
    u = str(prof.get("url") or prof.get("pdf_url") or "")
    m = re.search(r"archive\\.org/(?:details|download)/([^/?#]+)", u)
    return "book:" + (m.group(1) if m else u.rstrip("/").lower())


def cmd_auto(a):
'''
SEEN_NEW = ('    seen = set()\n    for prof in profs:\n        key = book_key(prof)\n        if prof["id"] in seen or key in seen:\n'
            '            print(f"{prof[\'_name\']}: skipped, the same book is already handled by another entry")\n            continue\n'
            '        seen.update({prof["id"], key})\n')
SEEN_OLD = "    seen = set()\n    for prof in profs:\n        if prof[\"id\"] in seen:\n            continue\n        seen.add(prof[\"id\"])\n"
STOP_OLD = "        report(prof, unset=None if carry else [\"carry\"], **fields)\n"
STOP_NEW = ('        cur = kosh.query(\'*[_id == $id][0].status\', {"id": prof["_job"]})\n'
            '        if cur == "stopped":                                  # stopped on the website: keep the progress, end the run\n'
            '            fields["status"] = "stopped"\n'
            '            fields["message"] = f"Stopped after page {done_to}; progress and drafts so far are kept. Press Read more now to continue."\n'
            '            stopped = "stopped by a reviewer"\n'
            + STOP_OLD)


def main():
    dry = "--dry-run" in sys.argv
    p = Path("job/kosha_pages.py")
    if not p.exists():
        sys.exit("run this in the koshalaya-automation repo root (job/kosha_pages.py not found)")
    raw = p.read_text(encoding="utf-8")
    nl = "\r\n" if "\r\n" in raw else "\n"
    t = raw.replace("\r\n", "\n")
    if "def book_key(prof)" in t:
        print("already patched")
        return
    for old in (JOB_FIELDS_OLD, GRAM_OLD, SEEN_OLD, STOP_OLD, "def cmd_auto(a):\n"):
        if t.count(old) != 1:
            sys.exit(f"SKIPPED: expected text not found exactly once: {old[:50]!r} (was job/kosha_pages.py changed by hand?)")
    t = t.replace(JOB_FIELDS_OLD, JOB_FIELDS_NEW).replace(GRAM_OLD, GRAM_NEW).replace(SEEN_OLD, SEEN_NEW).replace(STOP_OLD, STOP_NEW)
    t = t.replace("def cmd_auto(a):\n", BOOK_KEY, 1)
    t, n = re.subn(r"def ensure_job\(prof, r\):.*?(?=\ndef _norm_label)", lambda m: ENSURE_NEW.rstrip("\n") + "\n", t, count=1, flags=re.S)
    if n != 1:
        sys.exit("SKIPPED: ensure_job() not found")
    if not dry:
        shutil.copyfile(p, str(p) + ".bak")
        p.write_text(t.replace("\n", nl), encoding="utf-8", newline="")
    print("job/kosha_pages.py:", "would patch" if dry else "patched", "- commit and push")


if __name__ == "__main__":
    main()
