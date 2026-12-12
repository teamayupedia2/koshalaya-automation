# koshalaya-automation

Automation for **Koshalaya**, your Sanskrit / Ayurveda glossary (Sanity project, `glossary.ts`). It runs by itself on GitHub Actions and has its own small review website (Cloudflare Pages). It does not depend on the `samhitalay-automation` repo.

| Piece | Where it runs | What it does |
|---|---|---|
| `glossary.yml` | GitHub Actions, twice a day | **Links words**: fills the empty `entryId` of `chapterWords` words for lemmas Koshalaya has now (no AI). **Drafts**: finds the words your verses use that Koshalaya lacks (most used first) and has Gemini write a DRAFT entry for each. |
| `kosha-import.yml` | GitHub Actions, once a day | Reads a **scanned kosha** (e.g. Ashtanga Hridaya Kosha, archive.org) page by page, then writes drafts: new terms, or items to ADD to terms Koshalaya already has. Continues next day after a quota stop. |
| `review-app/` | Cloudflare Pages | Reviewers see the drafts, fix part of speech / gender / meanings, **Approve** or **Reject**. Their name is stored. |
| `glossary.yml` mode `export` | GitHub Actions (button) | Approved drafts -> `glossary_patch_*.json`, which you apply on your computer with `python sanskrit_glossary.py patch FILE`. |
| `local/` | your computer | The manual tools (`gemini_glossary.py`, `kosha_import.py`, `patch_glossary_ts.py`) from before. Optional. |

**Koshalaya's glossary pages are never written by these jobs.** Your own `sanskrit_glossary.py` stays the only writer; the automation only keeps review drafts (`glossaryDraft` documents) and fills `entryId` links. Nothing is published without a person's approval. No AI or model name is stored in Sanity.

## 1. Put it on GitHub
Unzip, then either **GitHub Desktop** (File > Add local repository > Publish repository, tick *Keep this code private*) or:
```
cd koshalaya-automation
git init && git add . && git commit -m "Koshalaya automation"
git branch -M main
git remote add origin https://github.com/YOUR-NAME/koshalaya-automation.git
git push -u origin main
```
Public repo = unlimited free Actions minutes; private = 2,000 min/month (the jobs stop early when Google is overloaded, so private is usually fine).
Never commit keys: `.env` is git-ignored and nothing here needs one.

## 2. Secrets and variables (GitHub > Settings > Secrets and variables > Actions)
**Secrets:** `GEMINI_API_KEYS` (comma separated; several keys only add quota if they are from different Google projects), `KOSHALAYA_TOKEN` (an **Editor** API token of the Koshalaya Sanity project: manage.sanity.io > API > Tokens). Optional: `SAMHITALAY_TOKEN` (read token).
**Variables:** `KOSHALAYA_PROJECT_ID` (and, optional, `SAMHITALAY_PROJECT_ID`, to also count the words of your Samhitalaya verses). You can instead type the ids into `job/settings.env`.
Models and limits are in `job/settings.env` (already filled with the model names your other repo uses; change them when Google renames models).

## 3. Review website (Cloudflare Pages)
Workers & Pages > Create > Pages > Connect to Git > this repo. Root directory `review-app`, build command `npm run build`, output `dist`. Do not add a `wrangler.toml`.
Settings > Variables and secrets (Production): `KOSHALAYA_PROJECT_ID` (Text), `KOSHALAYA_TOKEN` (Secret, the same Editor token), `REVIEW_USERS` (Text, e.g. `alice:pass1,bob:pass2`; letters/digits only). Redeploy.
Opening the site asks for a user name and password; the user name is saved as the reviewer.

## 4. First runs (Actions tab > Run workflow)
1. **Glossary**, mode `status`: checks the connection. Then mode `draft` with limit `10`: ten draft entries appear on the review site.
2. **Kosha import**: open `kosha/ashtanga_hridaya_kosha.json`, set `pdf_first` / `pdf_last` (PDF page numbers of the dictionary part; the archive.org viewer's "x/683" is the PDF page) and correct the abbreviation lists from the book's preface. Test with profile `ashtanga_hridaya_kosha`, first `79`, last `84`, max_pages `6`; the drafts are written when every page of the range is read.
3. After that the schedules do the rest. GitHub pauses scheduled workflows after 60 days without repo activity; re-enable with one click.

## 5. From approved draft to glossary
Actions > **Glossary** > Run workflow > mode `export` > download the `glossary-patch` artifact. On your computer:
```
python sanskrit_glossary.py patch glossary_patch_XXXX.json --dry-run
python sanskrit_glossary.py patch glossary_patch_XXXX.json
python sanskrit_glossary.py to-sanity            # then push-sanity, as usual
```
Run `export` again with **mark_exported** ticked so those drafts are not exported twice. The next scheduled run then links the new terms to the words automatically (`relink`).
A term Koshalaya already has only GAINS items (a sense, explanation, synonyms, references); no existing field is overwritten.

## Licence rules for koshalas
Each profile has `source_status`. `restricted` books are skipped (the 1968 Joshi *Ayurvediya Shabdakosha* is in copyright). `verify` (the 1936 Vaidya kosha: archive.org shows CC0 as the uploader's label) means: check before you publish its text. Links and notes: `kosha/*.json`.
Add another kosha: copy `kosha/_template.json`, fill the archive.org link and a one-sentence layout, add its name to `kosha/enabled.txt`. Works for headword-style dictionaries; verse-style nighantus need a different reading prompt.

## Optional: see drafts in the Koshalaya Studio
Add `studio/glossaryDraft.ts` to the Koshalaya schema. The jobs and the review site work without it.

## Files
`job/koshalaya.py` (Sanity + glossary lookup), `job/ai.py` (Gemini key / model rotation), `job/glossary_ai_daily.py`, `job/kosha_pages.py`, `job/settings.env`, `kosha/` (book profiles), `review-app/` (site + Pages Functions), `.github/workflows/` (`glossary`, `kosha-import`, `check` = every push must compile).
