# Reddit → Customer Avatars

> **Commands in this document are written `python`.** On Windows use `py` instead; on
> macOS and Linux use `python3`. The scripts print their own next-step commands using
> whichever is right for the machine they are running on, so you can copy those directly.


This turns real Reddit discussion into customer avatars. **Every quote has a link back to
the comment it came from**, so you can check any of it yourself.

It was built and tested on the first market it was built on's market (child and teen height). You can point it at a
different brand — see *Using it for a different brand* near the end.

---

## Before you start: do you have Python?

You do not need to install anything except Python. No accounts. No API keys. No paid
services.

Open a terminal and type:

**Windows** — `py --version`
**Mac** — `python3 --version`

If you see `Python 3.9` or a higher number, you are ready. If you see an error, install
Python from <https://www.python.org/downloads/>. On Windows, tick **"Add Python to PATH"**
while installing. Then close the terminal and open it again.

Everywhere below: **Windows users type `py`. Mac users type `python3`.**

---

## The short version

```
python run.py yourmarket
```

It will stop twice and tell you what to do. This is on purpose. Those are the two points
where your decision is better than a guess by the computer.

**You can stop it at any time.** Every answer from Reddit's archive is saved to your disk.
When you start again, it continues from where it stopped. In our test, a run that took 25
minutes the first time finished in 90 seconds the second time.

### Or use a web page instead of the terminal

```
py ui.py
```

Then open <http://127.0.0.1:8765/> in your browser. You get the whole run as eight numbered
steps, a live log, tick boxes for choosing subreddits, a download and an upload button for
the two AI steps, and a search page for the results where every link works. **The browser is
enough — you never have to go back to the terminal.**

**The page is only a window onto the same files.** It reads and writes exactly what the
terminal uses, so you can switch between the two in the middle of a run. If you delete
`ui.py`, everything else still works. We tested that.

---

## What it does, and the problem it solves

Reddit's own search only looks at **post titles**. It does not search comments. But the
useful material — how people really talk, what they fear, what they tried — is in the
comments.

There is no longer any way to search Reddit comments by keyword. We checked all three
possible routes in August 2026. All three are closed.

So this system works around the problem in a different way:

1. **Find the discussions** that are likely to contain what you want
2. **Download every comment** in them
3. **Filter on your own computer** — first with word patterns, then with an AI
4. **Pull out** pains, desires, beliefs, objections and exact quotes
5. **Group them into avatars** — but only inside one type of speaker at a time (this is
   explained below, and it is the choice that decides whether the avatars are real)
6. **Write one document per avatar**, with a link under every quote

Most of what it downloads is thrown away. That waste is the cost of the only method that
works.

---

## The two places it asks you something

### 1. Which subreddits to read

The script suggests a list, but it cannot judge a subreddit by its name alone. Searching
for "short" finds `r/short` — but also `r/Shortsqueeze` (stock trading) and
`r/shortscarystories`. And it will never find `r/ScienceBasedParenting` from the word
"height", even though that is one of the best sources.

So it gives you a list. The obvious ones are already ticked. The rest are turned off, and
you turn on any that belong. This takes about a minute.

> **This is where your knowledge of the market goes into the system.** The tool cannot do
> this part alone, and it does not pretend it can.

#### Two things about that list that are not obvious

Your ticks are saved in `out/<market>/subs.txt`, and the market file
(`markets/<market>.json`) has its own lists of subreddits. **They are two different files,
and they can disagree.**

**The market file is only read when the list is first built.** After that, `subs.txt` is
what actually runs. So adding a subreddit to the market file changes nothing until the
list is rebuilt — and rebuilding is what erases your ticks. That is the trap: neither
half is visible from the file you happen to be looking at.

This cost real work on 2026-08-27. A subreddit that does not exist, `r/Afrohair`, was
removed from the market file. It stayed in `subs.txt`, so it stayed in every run. At the
same time four subreddits that *had* been ticked by hand were missing from the market
file, and one press of "Search again for new ones" would have deleted all four without
saying so.

Both are now caught for you:

- Every run prints a `NOTE:` when the two files disagree, and says which subreddits are
  affected and in which direction.
- Rebuilding the list **refuses** if it would delete a subreddit you ticked by hand. It
  names them and tells you to add them to the market file first. `--force-drop` overrides
  it, and prints what it threw away.

**Second thing: `subs.txt` can hold your ticks, but never your reasons.** The file is
rebuilt from scratch every time the list is regenerated, so a comment you write into it —
*"removed, does not exist"*, *"promoted 25 Aug, important"* — disappears at the next
rebuild. One written on 2026-08-27 was gone within the hour.

**Put anything you need to remember in the market file instead.** Its `_note_*` fields
survive, they sit next to the setting they explain, and they are the only place in this
system where a *why* is safe.

### 2. The two handoffs to an AI

Two steps need an AI to read the comments and judge them. **Nothing in this system calls an
AI itself** — it writes the question, you take it to an AI, you bring the answer back. That
is why it needs no account, no API key and no spend.

There are two ways to do them.

**Download and upload (the default, and free).** On the web page, steps 5 and 7 each give you
a **Download** button and an **Upload** button:

1. Download the `.zip`. It holds one `.txt` per batch plus a HOW-TO.
2. Open each `.txt`, copy all of it, paste it into Claude or ChatGPT. The question is
   already written inside the file — you add nothing.
3. Save each reply as a `.json` file.
4. Upload them all back in one go. The page reads them in for you and moves on.

**Name the reply files whatever you like.** The page renames them itself. What it will not
do is guess which batch a file belongs to if you upload a partial set, so upload all of one
step's answers together.

**On the first market it was built on that was 4 files in step 5 and 12 in step 7 — 16 pastes.** Step 7 has more
because each answer is far longer, and an over-long reply gets cut off mid-sentence.

**Automatic.** Set an `ANTHROPIC_API_KEY` and add `--api`:

```
python run.py yourmarket --api
```

**How many comments the AI reads — and why it matters.** By default the AI reads only the
best comments, not all of them. This keeps the copy-and-paste work small. Control it with
`--top=`:

```
python scripts/relevance.py yourmarket --top=600     # read the best 600 (this is what we used)
python scripts/relevance.py yourmarket               # read everything
```

**Use the same `--top=` number every time in one run.** If you write the question files with
one number and read the answers back with a different one, the two will not match.

On the web page, there is a box for this so you do not need the terminal.

More comments means richer avatars but much more pasting. On the first market it was built on, `--top=600` gave 4
files in step 5 and 12 in step 7 — **16 in total**. Reading all 13,912 comments would have
given roughly 50.

---

## What you get

| File | What it is |
|---|---|
| `out/<market>/avatars/*.md` | **The main result.** One document per avatar |
| `out/<market>/quotes.csv` | **Every quote, with its Reddit link.** Use this to check |
| `out/<market>/avatars-summary.md` | How the groups were formed, and the command to repeat it |
| `out/<market>/extracted.csv` | One row per comment: pains, desires, beliefs, quotes |
| `out/<market>/relevant2.csv` | The comments that passed both filters |
| `out/<market>/relevant.csv` | The comments that passed the word filter only |
| `out/<market>/corpus.csv` | Everything downloaded, including what was removed |
| `out/<market>/_sample.md` | A sample to read by eye, grouped by type of speaker |
| `out/<market>/stats.json` | Counts by subreddit, month, speaker and group |
| `out/<market>/threads.csv` | Every discussion found, with its title and link |
| `out/<market>/subreddits.csv` | Which subreddits the material came from |
| `out/<market>/run-manifest.json` | The exact settings every step ran with |

**Also useful:** `python scripts/export.py <market>` writes smaller, paste-sized pieces of the
material as md, csv or jsonl — handy for giving one topic to a copywriter. It refuses to
export any row that has no Reddit link, and it always tells you if it cut anything.

`out/<market>/subs.txt` is **not** a result. It is the file you edit (see above), and the
script will not overwrite your choices.

---

## Three ways to check a run

**1. Are the quotes real?**

```
python scripts/verify.py yourmarket --n=12 --seed=0
```

This downloads those comments from Reddit's archive again, **ignoring the saved copy on
your disk**, and checks every quote against the fresh text. On our run it gives **36 of 36
matched**. The `--seed=0` part means you get the same sample we did, so you can hold us to
that number. Use `--all` to check every quote instead of a sample.

**2. What settings produced this?**

Open `out/<market>/run-manifest.json`. It records what every step ran with, so a result can
always be repeated. `avatars-summary.md` also prints the exact command at the top.

**3. Is the delivery folder up to date with the code?**

```
python scripts/package.py yourmarket --check
```

This fails loudly if any file in `delivery/` is older than the code that made it.
It also lists any file sitting in `delivery/` that nothing put there. That second
check exists because 292 MB of raw scrape data was once found inside
`delivery/system/out/` — someone had run the scripts from inside the delivery
folder, so the output was written there — while the check still said the folder
was current. A check that only compares the files it copies cannot see a file it
never copied.

---

## How to check the quotes by hand

Open `quotes.csv`, pick any ten rows, and click the links. The quote should appear word for
word.

You should not have to trust that, so it is also checked in the code: the system tests that
every quote is an exact copy of text inside its comment. **If it is not, the quote is
deleted and counted.** If an AI tidies up a quote or invents one, it is caught here, not in
your avatar document.

These are two different checks, and you need both. The check inside the code compares a
quote against the copy we already saved. If that copy were damaged, the check would still
pass. `verify.py` throws our copy away and asks Reddit again.

---

## Why the avatars are grouped the way they are

Comments are grouped **inside one type of speaker at a time**, never across all of them.

This matters more than it sounds. A worried mother and a man who never grew tall use *the
same words* — percentile, doctor, short, growth spurt. So grouping by words alone cannot
tell them apart.

We tried it that way first. It produced six avatars, but three of them were the same group
of parents, split only by whether they happened to write "percentile", "chart" or "curve".
Six avatars, four real people. And the result looked completely convincing.

So the AI decides *who is speaking* first, and the word grouping only runs inside a set of
people who are already alike.

**One thing to know:** if the `speaker` patterns in your market file are wrong, you will get
neat-looking avatars built on the wrong grouping. `python scripts/selftest.py <market>` is what
protects you from this. Run it.

---

## Using it for a different brand

You do not change any code. You add **four things**, then run one test.

**1. A market file** — copy `markets/yourmarket.json`, rename it to `markets/<yourname>.json`,
and edit it. The table below explains each part.

**2. Two prompt files** — copy these and rename them:

```
prompts/relevance-<yourname>.txt
prompts/extract-<yourname>.txt
```

Rewrite them for your topic. **The first line of each must say which market it belongs to:**

```
# MARKET: <yourname>
```

This line is not decoration. Without it, your market silently borrows the first market it was built on's prompts,
which ask whether a comment is about a child's height — and every one of your comments
would be thrown away. The test in step 4 catches this.

**3. Test cases inside the market file.** Two lists are required:

- `selftest_cases` — tricky examples for the word filter
- `llm_speaker_cases` — examples for the AI filter, including one person who *sounds*
  professional but is really a patient, and one genuine professional

**4. Run the test.** Nothing downloads until this passes:

```
python scripts/selftest.py <yourname>
```

If something is missing, it tells you exactly what.

**Then run it:**

```
python run.py <yourname>
```

**An honest warning:** this is an editing job, not a magic word. You still have to think
about which subreddits matter, what words your topic uses, and who is doing the talking.
What the design promises is that you never touch code — and that the machinery underneath is
already proven.

### What each part of the market file does

| Setting | What it means |
|---|---|
| `subreddit_prefixes` | Word beginnings, used to find subreddits by name |
| `seed_subs` | Subreddits where everything is on topic — every post is read |
| `curated_subs` | Large general subreddits — only matching posts are read |
| `thread_terms` | Words used to find discussions inside those large subreddits |
| `relevance.topic` / `.person` | A comment must match **both** to pass the first filter |
| `exclude` | Phrases that look right but are not (`"at the height of"`) |
| `exclude_subs` | Subreddits to ignore completely |
| `speaker` | Who is talking. Checked from top to bottom |
| `tiers` | Groups of subreddits, always reported separately |
| `stopwords` | Common words in *your* topic that should not form a group |
| `brief_example_avatars` | Optional. Avatars someone guessed in advance, compared afterwards |
| `since` | How far back to read |

### Two mistakes that will cost you a run

- **`relevance.person` must include every relationship named under `speaker`.** If `speaker`
  mentions "cousin" but `person` does not, comments about cousins are removed *before* the
  speaker check happens. That whole type of speaker then matches nothing — and everything
  still looks fine.
- **Never add the opposite market to `seed_subs`.** An early version had `r/tall` in it. With
  190,000 members, it would have filled the results with tall people's problems.

### A worked example: a genuinely different market

The system was built on one market (people worried about being too short) and then a
second was added — hair loss and scalp health — **without changing any code**. That second
market is what proved the design, and the useful part is how different its config had to be:

| | a height market | a hair-loss market |
|---|---|---|
| Who is speaking | parent, short person, observer, clinician | sufferer, stylist, observer, clinician |
| Words that mislead | "at the **height** of the pandemic" | "splitting **hairs** over the wording" |
| Wrong subject | seat height, screen height | dog hair, pet hair |
| Groups of subreddits | parent / teen / clinical / self | sufferer / community / haircare / clinical |

Notice the list of speakers is a **different shape**. A hair-loss market has no
parent-and-child pairing, but it does have a stylist who talks about *clients*. That is the
real lesson: the machinery stays the same, but deciding who your speakers are needs thought.
It is not find-and-replace.

**One honest note:** always run `python scripts/discover.py <market> --map` first and watch
for `0 posts; does this subreddit exist?`. Three invented subreddit names have got into
configs across two markets before that check existed.

---

## If something goes wrong

| What you see | What it means |
|---|---|
| `[429] backoff` | Reddit's archive is asking you to slow down. It handles this. Let it run |
| `[422] backoff` | Normal for this archive. One part of it is unreliable. It tries again |
| `No market config` | The market name does not match a file in `markets/` |
| `prompt was written for another market` | You are missing `prompts/<step>-<yourname>.txt`, or its `# MARKET:` line is wrong |
| `subs.txt already exists` | It is protecting your choices. Run without `--map` |
| `FRESHNESS FAILED` | No recent comments came back. Do not treat the results as complete |
| `VERBATIM CHECK: N blanked` | The AI invented quotes. If N is large, do not trust that batch |
| `no result for N` | The AI did not answer for N comments. Run those files again |
| `usage: python scripts/<name>.py <market>` | You left the market name off. It used to assume one, which meant running against the wrong brand without saying so |
| `REFUSING: regenerating would drop N subreddit(s)` | You ticked subreddits by hand that the market file does not list. Add them to the market file, or pass `--force-drop` to throw them away on purpose |
| `NOTE: subs.txt and markets/... disagree` | The saved list and the market file describe different subreddits. Neither is wrong automatically — the message says which way round it is |
| `returned NOTHING; check the name or the terms` | That subreddit gave back no posts at all. Usually a spelling mistake, or a subreddit that does not exist |
| `all already collected wholesale` | Not a problem. That subreddit's posts were already pulled by an earlier step |
| `hit the limit, but below the gate already` | Not a problem. The search filled up, but had already reached subreddits too small to use |
| `ELIGIBLE SUBS MISSING` | The search filled up while still finding usable subreddits. Use a longer or more specific prefix and build the list again |
| One discussion dominating | Any percentage is really describing that one discussion |

---

## What this cannot do

- **No upvote numbers.** The archive saves comments when it first sees them, so almost every
  score is `1`. "Most upvoted quote" is not available from any free source.
- **Deleted comments are gone** for good.
- **Subreddits are found by name**, so your own list matters a lot.
- **Discussion search is rough.** Searching r/Parenting for "height" also returns posts about
  weight and car seats. All the accuracy comes from filtering afterwards.
- **Most discussions are small** — the usual one has about 3 comments. How long a run takes
  depends on how many discussions there are, not how many comments.
- **The AI reads a sample, not everything.** On the the first market it was built on run it read about 600 of the
  13,912 comments that passed the first filter — the richest ones, shared out evenly between
  types of speaker so no voice is missed. **An avatar's comment count describes that sample,
  not the market.** Treating "98 comments" as market share would be wrong.
- **Live reddit.com cannot be checked by a script.** Its API answers 403 and old.reddit
  blocks robots. Quotes are checked against the archive instead. *You* clicking a link is not
  blocked — and that is the check that counts.

## A note on where the data comes from

This does not use Reddit's own API on purpose: the free version is for non-commercial use,
and this is commercial work. It also does not use PullPush, which now says it does not give
free access to scripts.

Everything comes from Arctic Shift, and deliberately slowly. It is run by volunteers, and it
is the only source left.

The comments are public, but usernames are personal data. This keeps everything on your own
computer and stores quotes without usernames. Please keep it that way.
