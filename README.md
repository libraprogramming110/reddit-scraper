# Reddit → customer avatars

Build evidence-backed customer avatars for a brand from real Reddit discussion, where
**every quote links back to the comment it came from.**

Scrape a topic's subreddits, filter ~90% mechanically, have an AI read a sample, extract
research fields, cluster them into avatars, then verify every quote by re-downloading the
comment and checking the words still match.

It ships as an **agent skill**, so an AI agent can run the whole thing with you answering
questions in plain language — you never open a text editor and never write a regex.

---

## Install

```
git clone https://github.com/libraprogramming110/reddit-scraper.git
cd reddit-scraper
python skill/install.py
```

That copies it into `~/.claude/skills/reddit-avatars/`. Then ask your agent for customer
avatars and it will pick the skill up.

Windows users: `py` instead of `python`. macOS and Linux: `python3`.

**Requirements: Python 3.9 or newer. Nothing else** — no pip install, no dependencies.
Everything is standard library.

---

## Or run it yourself

You do not need an agent. The command line does the same work:

```
python run.py <market>
```

Read **[USAGE.md](USAGE.md)** for the full walkthrough. Read
**[skill/SKILL.md](skill/SKILL.md)** for the method — what the gates are, what goes wrong,
and why each guard exists.

---

## What you supply

The pipeline is complete. What it does not have is a **market** — that is three files:

```
markets/<name>.json          copy markets/example.json
prompts/relevance-<name>.txt copy prompts/relevance.example.txt
prompts/extract-<name>.txt   copy prompts/extract.example.txt
```

Each template lists every field with a note explaining what it is for. The agent skill
writes all three for you from an interview (Stage 0), then proves the filters on real
examples before anything downloads.

A clone with no market says so honestly:

```
$ python run.py
Usage:  python run.py <market>
Markets available: (none)
```

---

## How it works

| Stage | What happens |
|---|---|
| 0 | Interview → market config and prompts, then the filters are proved on real examples |
| 1 | Contract test. **Nothing downloads until this is green** |
| 2 | Subreddit candidates are ranked and tiered; a human ticks the list |
| 3–5 | Find threads, pull every comment, filter locally |
| 6–7 | An AI reads a sample: is it relevant, who is speaking, what do they say |
| 8 | Cluster into avatars |
| 9 | **Re-download the comments and check every quote survived the round trip** |
| 10 | Read the avatars critically and accept or reject |

Six of those stages are **hard stops** where a human has to look at output and approve.
That is deliberate. Every serious defect found in this system was found by looking at
output, never by a check failing — the failures are silent and the results look fine.

---

## The AI stages are model-agnostic

Nothing here calls an AI. The two AI stages talk through **files**:

```
prompts/batches/relevance-01.txt   →  an AI reads it  →  replies/relevance-01.json
```

Each batch is a complete, self-contained prompt. Each reply is a JSON array keyed by
comment id. A person with a browser can fill it by hand. GPT can do it sequentially. An
agent can fan out one subagent per batch. All three produce identical files, and every
downstream stage validates what it gets against the batch it came from.

There is an optional `--api` path for Anthropic's API if you have a key, but it is a
shortcut, not the contract.

---

## Where the data comes from

[Arctic Shift](https://arctic-shift.photon-reddit.com), a public Reddit archive. It is the
only remaining source — PullPush refuses scripted access as policy, and Reddit's own API is
non-commercial-only.

It is **run by volunteers.** This tool paces at 3 seconds between requests, backs off hard
on 429, and caches every response so nothing is ever fetched twice. Please do not remove
those limits or run it in parallel.

**Identify yourself before you run a sweep:**

```
Windows        set REDDIT_AVATARS_CONTACT=you@example.com
macOS / Linux  export REDDIT_AVATARS_CONTACT=you@example.com
```

That goes in the User-Agent. Unset, you are an anonymous scraper against a free service
somebody else pays for.

---

## Licence

MIT. See [LICENSE](LICENSE).
