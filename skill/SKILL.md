---
name: reddit-avatars
description: Build evidence-backed customer avatars for a brand from real Reddit discussion, where every quote links back to the comment it came from. Scrapes a topic's subreddits, filters ~90% mechanically, has an AI read a sample, extracts research fields, clusters them into avatars, and verifies every quote against a fresh download. Use when the user wants customer avatars, voice-of-customer research, "what do customers actually say", audience research from Reddit, or hands over a brand and asks who its customers are and how they talk. Runs a gated pipeline with hard stops - it is not a one-shot generator.
---

# Reddit → customer avatars

> **Commands in this document are written `python`.** On Windows use `py` instead; on
> macOS and Linux use `python3`. The scripts print their own next-step commands using
> whichever is right for the machine they are running on, so you can copy those directly.


You are running a research pipeline, not writing a document. Roughly 3,500 lines of tested
Python already do the deterministic work. **Your job is the judgement the scripts cannot do**:
the intake interview, judging subreddit candidates, answering the AI batches, and reading the
finished avatars critically.

**Do not reimplement any stage.** If you find yourself writing a scraper, a filter or a
clustering routine, stop — the script exists and has been measured against real data.

---

## The one rule that has caused every serious bug in this system

> **Every market-specific value lives in `markets/<name>.json`. Nothing market-specific goes
> into a script.**

Eleven violations of this rule have been found so far. Each one produced a *clean run with a
wrong answer*, not an error. Examples that actually happened:

- A hardcoded speaker list meant a second market would have produced **zero avatars**, silently.
- A hardcoded stopword list meant a hair-loss market **silently discarded "daughter"** — possibly
  the very word separating two of its avatars.
- Four example avatars hardcoded from one client's brief printed into **every** market's summary.

**If you are tempted to write a market's vocabulary into a script, that is the bug.** It goes in
the config.

---

## What this pipeline gets wrong, and how it hides it

Read this before you run anything. Every real defect found in this system was found by **looking
at output**, never by a check failing. The gates below exist because of specific, measured
failures:

| What happened | How it looked at the time |
|---|---|
| 26 comments were labelled `clinician`. **None** stated a profession — five explicitly denied it ("I am not a doctor but…"). The prompt showed the model `r/endocrinology` and it inferred a job from the setting. | A clean run. A confident avatar. Shipped to a client. |
| 9 of the 10 real clinicians in the corpus **never reached the model**, because the sampler balanced across a regex label that could not see "Pediatrician here." | The sample looked balanced. |
| The model was sent 203 rows and returned 140. The 63 missing were written up as a deliberate cap. | One line of output nobody read. |
| 292 MB of raw scrape data sat inside the deliverable folder. | The staleness check said "current". |

The pattern is always the same: **the failure is silent, and the output looks fine.** That is why
you stop and show your work at the gates, and why you never skip one to save time.

---

## The portability contract — read this before assuming you can fan out

The two AI stages talk to you through **files**, not through an API:

```
prompts/batches/relevance-01.txt   →  you read it  →  prompts/batches/replies/relevance-01.json
prompts/batches/extract-01.txt     →  you read it  →  prompts/batches/replies/extract-01.json
```

Each batch file is a **complete, self-contained prompt** with the comments already appended.
Each reply is a JSON array keyed by comment id. There is no SDK, no tool name, and no assumption
about which model you are.

**This is the contract. It is the whole reason the system is model-agnostic.** A person with a
browser can fill it by hand. GPT can fill it sequentially. Claude Code can fan out one subagent
per batch. All three produce identical files, and every downstream stage validates what it gets
against the batch it came from.

**Fan-out is an optimisation, never a requirement.** Batches run 48–184 KB; a full corpus is 26
of them, which is too much for one context. If you are Claude Code, spawn one subagent per batch
and have each write its own reply file. If you cannot, do them one at a time. Do not change the
file contract to suit your architecture.

### Answering a batch

1. Read the batch file **in full**. The instructions at the top are not boilerplate — they carry
   the direction rule ("this research is about SHORT, not TALL") that the whole filter depends on.
2. Return **one object per comment id you were given**, and nothing else.
3. **Never guess the subreddit, and never let setting imply identity.** You are not told where a
   comment was posted, deliberately. A medical subreddit is mostly patients asking questions, not
   doctors answering them.
4. `clinician` requires the person to state their own professional standing. Clinical vocabulary
   is not enough — patients learn the words and use them fluently.
5. Write the reply with a file-writing tool, **not a shell heredoc**. Quoting breaks the JSON.
6. If a reply is truncated, continue it and append. Do not silently return fewer rows.

---

## Setup — where a run lives

**Every command below runs from this skill's `system/` folder.** That is where `scripts/`,
`prompts/`, `markets/` and `run.py` live, and every path in this document is relative to it.

The scripts default to writing beside themselves. In an installed copy that folder is not yours
to write to, and a run must not leave a 64,000-comment cache inside the tool. **So set this
before any command:**

```
Windows        set AVATAR_WORKSPACE=C:\path\to\runs\<market>
macOS / Linux  export AVATAR_WORKSPACE=/path/to/runs/<market>
```

Everything a run reads or writes then lives there: `markets/`, `prompts/`, `out/`. Reads fall
back to the installed copy, so a new market can use the shipped prompts while keeping its own
config and output in the workspace. **Writes never fall back.**

If you forget, the scripts refuse to run rather than quietly writing into the tool. They know
they are an installed copy because the installer left a marker file in the folder — not by
recognising the path, which would stop working the moment somebody installed somewhere else.
Do not work around it by deleting the marker; set the variable.

Confirm it before doing anything expensive: `python run.py` with no arguments lists the markets it
can see. If a market you just wrote is missing, the variable is wrong.

**Keeping the install honest:** this skill is a *copy* of the pipeline. A copy that drifts from
the source is the failure this project has already had — a deliverable once shipped the exact
defect the folder next to it had fixed, and nothing errored because nothing was checking. If the
source tree is available, `python skill/install.py --check` from it reports drift and any file a run
left behind.

---

## The gated workflow

A gate is a hard stop. **You do not pass one by deciding the answer looks fine.** You show the
user what happened and wait.

| Stage | Command | Gate |
|---|---|---|
| **0 · Intake** | interview the user → write `markets/<name>.json` + both prompts | 🚪 approve |
| **0b · Prove the filters** | show PASS/FAIL on real examples | 🚪 approve |
| **1 · Contract test** | `python scripts/selftest.py <market>` | fail = stop |
| **2 · Subreddits** | `python scripts/discover.py <market> --map` | 🚪 tick + save |
| **3 · Find threads** | `python scripts/discover.py <market>` | — |
| **4 · Download comments** | `python scripts/fetch.py <market>` | — |
| **5 · Sort and filter** | `python scripts/report.py <market>` | — |
| **5b · Tune the filters** | show what was dropped and why | 🚪 accept or revise |
| **6 · Relevance + speaker** | `python scripts/relevance.py <market>` → answer batches → `--collect` | — |
| **7 · Extract fields** | `python scripts/extract.py <market>` → answer batches → `--collect` | — |
| **8 · Build avatars** | `python scripts/avatars.py <market>` | — |
| **9 · Verify grounding** | `python scripts/verify.py <market> --n=12 --seed=0` | fail = stop |
| **10 · Review** | read the avatars and critique them | 🚪 accept |

---

### Stage 0 · Intake

Interview the user in plain language. **They never open a text editor and never write a regex** —
you turn their answers into config.

Ask:

- The brand, the product, and who is being researched.
- Who is likely doing the talking. (Parents? The person themselves? A professional?)
- **Words the market actually uses**, and **words that look right but are not.** This second one
  matters more than it sounds — "at the height of the pandemic" was a real contaminant.
- Any subreddits they already know.
- How far back to read.

Then write:

- `markets/<name>.json` — copy `markets/example.json`, which lists every key with a `_note_*`
  field explaining what it is FOR. Keep those notes and add your own reasoning to them; the
  reason a value is what it is is the part nobody can reconstruct later.
- `prompts/relevance-<name>.txt` and `prompts/extract-<name>.txt`, each with `# MARKET: <name>`
  **on line 1**. Start from `prompts/relevance.example.txt` and `extract.example.txt`, which mark
  every market-specific section you have to write.
- `llm_speaker_cases` and `selftest_cases` in the config.

**The prompts are per-market and this is not optional.** The shipped `relevance.txt` opens with
"a customer-research project about CHILD AND TEEN HEIGHT GROWTH". Run a hair-loss market against
it and every comment is rejected as irrelevant: a clean run, an empty corpus, no error. The
`# MARKET:` header exists so `selftest.py` catches that. A fallback is allowed; a **silent**
fallback to someone else's prompt is not.

🚪 **Show the user the config in plain English — not the JSON — and get approval.**

---

### Stage 0b · Prove the filters before trusting them

Do not ask the user to approve a regex. Run the drafted rules on real examples and show
**behaviour**:

```
KEEP   "my son is 8 and short for his age"          PASS
KEEP   "she fell off her growth curve"              PASS
DROP   "at the height of the pandemic"              PASS
DROP   "adjust the seat height on the chair"        PASS
DROP   "my daughter is 99th percentile, so tall?"   PASS
```

This is nearly free — `selftest.py` already runs exactly this shape of case. You are writing
`selftest_cases` from the interview and showing the result. Those cases then stay in the config
as permanent regression tests.

**A new market must supply its own cases.** The traps are market-specific, but the *shapes*
repeat: a curly apostrophe, an HTML entity, an idiom that looks on-topic, a speaker-precedence
case, and a relation named in `speaker.*` but missing from `relevance.person`.

🚪 **The user judges behaviour, never syntax.**

---

### Stage 1 · Contract test — nothing downloads until this is green

```
python scripts/selftest.py <market>
```

Red here means a config that cannot work. Downloading 64,000 comments against a broken filter
costs two hours and produces nothing. **Do not proceed on a failure, and do not "fix" it by
loosening the test.**

---

### Stage 2 · Subreddits — the human curation gate

```
python scripts/discover.py <market> --map
```

This writes two files. **Read `out/<market>/candidates.csv`, not just `subs.txt`.**

`subs.txt` is the file the user ticks, and it shows the plausible candidates in full plus the
first 40 of each weak tier. `candidates.csv` holds **every** candidate — often over a thousand —
with a suggested tier, how many market words its description uses, and the reason it landed
where it did. Read the CSV. It is a few hundred KB and it fits in your context; that is the
whole reason it exists.

**Do not just tick the suggestions.** The tiers come from a regex, and a regex cannot judge what
a community is *for*. Measured on a real market, the old version of this stage rejected 7 of the
21 subreddits that market was already using — because it asked "is this subreddit ABOUT the
problem?" when the useful question is "do the customers talk there?". A hair-loss market needs
r/curlyhair and r/HaircareScience, and neither describes itself as being about hair loss.

So the tiers are a starting point you are expected to overrule:

- **`wholesale`** — the description matches the market directly. Usually right.
- **`keyword`** — adjacent; may host the discussion. **This is the tier that needs you.** It is
  the largest, and a high market-word count is correlated with relevance but not the same thing:
  a subreddit can score 2 and still be about celebrities rather than customers.
- **`weak` / `junk`** — deprioritised, never discarded. Check the junk reason before accepting
  it. One real subreddit was demoted for the token `porn`, because its description said "hair
  porn" — community idiom for attractive-hair photos.

**Then recommend, with your reasoning, and have the user tick.**

Why a human is in the loop here: the archive can only find subreddits whose **name** matches a
prefix. Searching "short" returns r/short and r/shortguys — and also r/Shortsqueeze (stock
trading) and r/shorthairchicks. It cannot find r/ScienceBasedParenting or r/AskDocs from the word
"height" at all, even though both host the discussion. **No regex separates those. Domain
knowledge enters the system here and nowhere else.**

Two things to watch, both learned the hard way:

- **Never add a subreddit without seeing it return posts.** Three have now been written into
  configs from assumption and did not exist in the archive at all. Two were caught by the sweep
  reporting `+0`; the third sat in the keyword tier, where nothing warned, and survived for days.
- **`subs.txt` holds ticks but never reasons.** It is rebuilt from scratch on every `--map`, so a
  comment written into it dies at the next regeneration. Anything that must be remembered — why a
  subreddit was promoted, why one was removed — goes in the market config's `_note_*` fields.
- **The config and `subs.txt` are two files that can disagree.** The config is read only when the
  list is first built; after that `subs.txt` is what runs. The run prints a `NOTE:` when they
  diverge, and regeneration refuses if it would delete a hand-ticked subreddit. **Do not reach for
  `--force-drop` to get past that refusal** — it is telling you the config needs updating.
- **Watch for the inverse market.** r/tall was seeded carelessly into a market about *short*
  children — 189k subscribers of tall-people complaints would have swamped the corpus and
  dominated the avatars.

🚪 **Tick and save before going further.**

---

### Stages 3–5 · The scraping stages are not agent work

**Run these as-is and do not "help".** If an agent improvises here, runs stop being reproducible.

- **Never parallelise HTTP.** Fan-out is for the AI stages, where the work is local. The archive
  is volunteer-run, is the **only** remaining source, paces at 3 s, and has already returned a
  429 mid-sweep. Losing it would leave this pipeline with nothing.
- **Never run two markets at once.** Concurrent scraping has crashed this machine twice.
- **A long run is not a failure.** `fetch.py` takes 40 minutes to 2 hours. It is resumable, every
  response is cached, and it checkpoints every 100 threads. Background it and wait. Do not kill
  it and do not add a timeout.
- **Never silently truncate.** If `--max-threads` is used, say so in the summary — the script
  already prints "deliberate subset, not everything available". Carry that wording through.
- **Read the sweep output for subreddits that stopped early.** Posts are pulled oldest-first, so
  every way a sweep can stop eats the *most recent* material, not the tail. A subreddit frozen
  years before the others is a page-limit artefact, not a quiet subreddit — the run says so, and
  the fix is `max_pages` in the config. One market shipped with its flagship subreddit contributing
  nothing after April 2021 while having posts through 2026.

---

### Stage 5b · Tune the filters against what they actually dropped

Filters used to be written blind, with their effect discovered 40 minutes later. Instead, after
`report.py`, tell the user **what was dropped and why, with real examples**:

> "400 comments were dropped by the idiom rule. Here are 12 of them — these three look like real
> customers to me."

The user adjusts, and you **re-filter from the cache. It is free and re-downloads nothing.**

🚪 **Accept or revise.**

---

### Stages 6–7 · The AI stages

Both follow the same shape:

```
python scripts/relevance.py <market>            # writes the batches
   → you answer every batch into replies/
python scripts/relevance.py <market> --collect  # reads them back
```

**`--top=` must be identical between the batch-writing run and `--collect`.** If they differ, the
row sets diverge and labels land on rows that were never asked about — silently, because every id
still validates against the corpus. The value is recorded in `run-manifest.json` and read back on
`--collect`, so let it do that rather than retyping it.

**Both stages now stop on a shortfall.** If the model returns fewer rows than it was asked about,
the stage exits non-zero and writes nothing. The message names the batch file holding the missing
ids. Re-run only that one and collect again — answered batches are re-read from disk, so nothing
is repeated. **Do not work around this.** The rows a model skips are not a random sample: long,
dense, awkward comments are the ones that get omitted, and those are disproportionately the
clinicians.

A row also counts as missing if **every one of its fields came back empty** — including when the
verbatim check emptied them because the quotes were not in the source. That is the case where a
model invented all three quotes for a comment. It used to be dropped in silence while the run
reported success.

**Raising `--top` does not buy you more of a rare speaker type.** This is the least obvious thing
in the pipeline and it decides what the sample depth is actually worth. The sampler round-robins
across speaker buckets, so a bucket runs out when the corpus runs out of that speaker. Measured on
a real 13,912-comment corpus where the regex labelled exactly 20 rows `clinician`:

| `--top` | clinicians reaching the model | share of the sample |
|---|---|---|
| 600 | 20 | 3.3% |
| 2,000 | 20 | 1.0% |
| 8,000 | 20 | 0.25% |

Every increase adds common speakers and **dilutes** the rare one. Worse, the loop is closed: all
15 clinicians the model confirmed came from those same 20 regex-labelled rows, and none were found
in any other bucket — the model can only rescue a speaker the sampler shows it.

So: **a rare voice scales with the CORPUS, not with `--top`.** If a class looks thin, read more of
the market — more subreddits, a longer window — or widen the speaker pattern in the config. Do not
raise `--top` and expect it to help, and never tell the user that it will.

---

### Stage 8 · Build avatars

```
python scripts/avatars.py <market>
```

Run it with **no flags** unless you have a reason. It resolves the minimum cluster size from the
extract and prints what it chose. A UI once passed `--min=5` while the CLI defaulted to 25, so
the same button and the same command produced different avatars and neither said so.

Two invariants to check afterwards:

- **Every avatar is one speaker type.** Verify this after any clustering change.
- **`other` is never a speaker group.** It is the model's "none of the above" label, not a
  customer segment.

---

### Stage 9 · Verify grounding

```
python scripts/verify.py <market> --n=12 --seed=0
```

This re-downloads a sample of comments **with the cache off** and checks every quote against the
freshly fetched text. It is a different check from the in-code verbatim test, which compares a
quote against the copy already held — if that copy were damaged, the in-code check would still
pass. **You need both.** A failure here stops the run.

---

### Stage 10 · Review — read the avatars like a sceptic

This is the stage you are genuinely better at than the scripts. Read every avatar document end to
end and ask:

- Does each one describe a **person**, or just a bag of co-occurring words?
- Is any avatar named after an **artefact** rather than a customer? One shipped as "Threads Reddit
  Stumpy" — a customer group named after the website it was scraped from.
- Are two avatars **the same people**? The summary reports the closest surviving pair as a
  percentage. Anything near the merge threshold needs disclosing, not hiding.
- Click three permalinks. Does the quote appear word for word?
- Does a `clinician` avatar contain **actual declarations**? Read the full source text, not the
  extracted summary.

🚪 **Accept or reject.**

---

## Before any hand-over: run the whole thing small, once

**A stage-by-stage review does not find boundary bugs.** This is the most expensive lesson in
this document and it was learned last: an entire evening of reviewing each stage in isolation
found real defects in every one of them, and missed two that a single small end-to-end run
found in minutes.

- The reply parser read `utf-8`. Notepad — the editor the instructions effectively send the
  operator to — writes a byte-order mark, so a perfect 150-row reply was rejected as "not valid
  JSON". Every stage passed its own tests.
- The model returned an unescaped `"` inside a quoted value — inevitable, because the job is
  copying verbatim text and people quote words. One character, and the whole 50-row batch was
  refused.

Both live at the boundary between a human, an editor, and a model. No unit test touches that
seam, and no amount of reading the code will show it to you.

**So the last gate before any hand-over is a cheap throwaway run:** a small market, a tiny
sample, an isolated `AVATAR_WORKSPACE`, all the way from intake to grounding. It costs minutes.
Skipping it is how a system that passes every check still fails on the user's first attempt.

---

## What to tell the user at the end, without being asked

State these plainly. They are limits, not failures, and hiding them is how the system loses trust:

- **How many comments the model actually read**, against how many were relevant. A sample is a
  sample; avatar counts describe the sample, **not market share**.
- **Every cut between the market and the avatars, not just the last one.** There are three, and
  each is invisible from the others' numbers: how many threads were *discovered*, how many of
  those were *fetched* (`--max-threads` takes the biggest first), and how many comments the model
  *read* (`--top`). A run once reported "64,083 comments, 2021 to 2026" while 41% of its threads
  stopped before 2024 and only 1 in 7 discovered threads had been fetched. Every number was true.
  The shape was not.
- **The date range per subreddit, not just overall.** An overall range hides a subreddit that
  stopped years ago. Check `threads.csv` for any subreddit whose newest thread is far behind the
  others before quoting a range.
- **How thin a rare class is.** If a clinician avatar rests on 15 comments out of 13,912, say so.
- **Any avatar pair that is close to merging**, with the number.
- **Scores are meaningless.** Archives capture at ingest, so nearly everything reads `score=1`.
- **Live reddit.com cannot be verified programmatically** (bot-wall). Archive re-fetch is the
  strongest available proof; a human clicking a permalink is not blocked.

Every result must state the parameters that produced it. `avatars-summary.md` writes its own
reproduction command; `run-manifest.json` records the rest.

---

## Never

- **Never touch Google Drive.** Assemble locally and hand over. This is a standing instruction.
- **Never show the model which subreddit a comment came from.** Where someone posts is not who
  they are.
- **Never edit a file inside `delivery/`** — it is generated. Edit the source and repackage, or
  the next build silently wipes your change.
- **Never edit these scripts by Python string replacement.** `\n` becomes a real newline and
  breaks the file. Edit by line index or use a file-editing tool.
- **Never treat a script that reports success as proof.** 15 captures once logged `ok` and were
  blank. Look at the output.
