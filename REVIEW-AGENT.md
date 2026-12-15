# The review agent

A second reader for the glossary drafts. It works through the "To review" queue before a person does and writes an opinion into every draft;
the review website (Glossary tab) shows it, filters by it, and approves everything it found right with one click.
It never writes a glossary entry, never invents a meaning, and never touches anything that is not a pending `glossaryDraft`.

## What it checks

1. Without AI: the word is a clean Devanagari word; there are meanings; every meaning is in the right script (Hindi in Devanagari, English in Latin ...);
   no OCR debris (digits, stray symbols); no gender on a verb; an exact copy of another draft; an entry that only says "see X".
2. With AI (Gemini, `job/ai.py`): the draft against the **printed text** it was read from. The AI must quote the line that supports the meaning;
   if the quote is not really in the printed text, its confidence is cut. A draft with no printed text can never be more than 85% sure.

Result in `agent`: `ok` (looks right) · `fix` (nearly right, the corrected entry is attached: "Use the agent's fix") · `reject` (unusable: not a word, empty, duplicate)
· `check` (a person must look), with a confidence and short reasons.

An entry that says "see कलोड्यम्" gets `fix` with the meanings of कलोड्यम्, when that entry is already in the glossary or approved.

## Switching it on, step by step

1. Add the settings block to `job/settings.env` (the installer does it) and push. Secrets needed: `GEMINI_API_KEYS`, `KOSHALAYA_TOKEN`.
2. Actions > **Review agent** > Run workflow > mode `shadow`. It checks up to `REVIEW_AGENT_MAX_PER_RUN` drafts per run; the schedule continues.
3. Open the Glossary tab: every checked draft shows the agent's verdict; the chips filter by it.
4. Keep reviewing as before, or approve the "agent looks right" ones with the bulk button after a look at a few. Every decision a person makes is compared with the agent's opinion:
   the line at the top of the Glossary tab shows "agreed on N of M decisions".
5. When the agreement is high and M is large (the settings ask for 95% of 100), you may set `REVIEW_AGENT_MODE=auto`. Until the numbers are there, `auto` runs as `shadow` by itself.
6. In auto mode the agent decides alone only for: clear `ok` drafts with printed text, from cleared sources, outside the spot-check sample (10% of them stay for a person);
   and exact duplicates / empty junk (rejects need no AI). Everything it decided says "decided by the agent" and **Back to "To review"** undoes it.

Sources marked `verify` or `restricted` in `kosha/*.json` are never decided by the agent. The agent approves drafts only; exporting them into the glossary stays a separate step.

## Other modes

`stats` prints the agreement. `reset` removes the agent's opinion from the pending drafts (use it after changing the model or the rules). Rule changes bump `AGENT_VERSION`
in `job/review_agent.py`, which makes the next run check everything again.
