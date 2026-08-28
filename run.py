"""One command for the whole pipeline.

    py run.py <market>

Resumable. Every archive response is cached to out/<market>/raw/, so re-running after an
interruption re-reads from disk instead of re-fetching. Stopping this at any point costs
you nothing but the time already spent.

The two LLM stages pause and tell you what to do, because they need either a paste into
Claude/ChatGPT or an API key. Everything else runs unattended.
"""

import os
import subprocess
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent
PY = sys.executable
# What to PRINT in the hints. sys.executable runs the scripts correctly but is
# an absolute path; `py` is the Windows launcher and does not exist elsewhere.
PY_NAME = "py" if sys.platform == "win32" else "python3"

# Python 3.9 is where dict ordering, f-strings and datetime.UTC all behave as this code
# assumes. A plain-English message beats a traceback for someone who did not write it.
if sys.version_info < (3, 9):
    print("This needs Python 3.9 or newer. You have "
          f"{sys.version_info.major}.{sys.version_info.minor}.")
    print("Install from https://www.python.org/downloads/ and run this again.")
    sys.exit(1)


def step(n, total, title, script, args, pause_after=None):
    print("\n" + "=" * 68)
    print(f"STEP {n}/{total} — {title}")
    print("=" * 68, flush=True)
    r = subprocess.run([PY, str(ROOT / "scripts" / script)] + args)
    if r.returncode != 0:
        print(f"\nStopped at step {n} ({script}). Nothing after this has run.")
        print("Fix the problem above and run the same command again — finished work")
        print("is cached, so you will not repeat it.")
        sys.exit(r.returncode)
    if pause_after:
        print("\n" + "-" * 68)
        print(pause_after)
        print("-" * 68)
        sys.exit(0)


def main():
    args = sys.argv[1:]
    market = next((a for a in args if not a.startswith("-")), None)
    if not market:
        ws = Path(os.environ.get("AVATAR_WORKSPACE") or ROOT)
        avail = sorted({p.stem for d in (ws / "markets", ROOT / "markets")
                        for p in d.glob("*.json")})
        print(f"Usage:  {PY_NAME} run.py <market>")
        print("Markets available:", ", ".join(avail) or "(none)")
        sys.exit(1)

    use_api = "--api" in args
    out = Path(os.environ.get("AVATAR_WORKSPACE") or ROOT) / "out" / market
    total = 9

    step(1, total, "check the market filter", "selftest.py", [market])

    if not (out / "subs.txt").exists():
        step(2, total, "propose the subreddit map", "discover.py", [market, "--map"],
             pause_after=(
                 f"OPEN  out/{market}/subs.txt\n\n"
                 "It lists the subreddits this will read. The [rejected] section holds\n"
                 "candidates found automatically — move any good ones into [wholesale]\n"
                 "or [keyword] and delete the leading '#'.\n\n"
                 "A name search cannot tell r/short from r/Shortsqueeze, which is why\n"
                 "this asks you. It takes about a minute.\n\n"
                 f"Then run the same command again:  {PY_NAME} run.py {market}"))
    else:
        print(f"\nSTEP 2/{total} — subreddit map already approved "
              f"(out/{market}/subs.txt)", flush=True)

    step(3, total, "find threads", "discover.py", [market])
    step(4, total, "pull every comment in those threads", "fetch.py", [market])
    step(5, total, "build the corpus", "report.py", [market])

    llm_args = [market] + (["--api"] if use_api else [])
    if use_api:
        step(6, total, "filter and label speakers (API)", "relevance.py", llm_args)
        step(7, total, "extract research fields (API)", "extract.py", llm_args)
        step(8, total, "build avatars", "avatars.py", [market])
        # Grounding is a claim the deliverable makes, so the pipeline makes it too
        # rather than leaving it to a command only the author knows about. Re-downloads
        # a sample by comment id with the cache OFF and re-checks every quote against
        # the fresh text -- a different failure from the in-code verbatim check, which
        # compares a quote to the body we already hold.
        step(9, total, "verify quotes against a fresh download", "verify.py",
             [market, "--n=12", "--seed=0"])
        print(f"\nDone. Read out/{market}/avatars/ and check any quote via "
              f"out/{market}/quotes.csv")
    else:
        step(6, total, "prepare the LLM batches", "relevance.py", [market],
             pause_after=(
                 "The next two steps need Claude or ChatGPT.\n\n"
                 "1. Follow prompts/batches/relevance-HOW-TO.txt\n"
                 f"2. Then:  {PY_NAME} scripts/relevance.py {market} --collect\n"
                 f"3. Then:  {PY_NAME} scripts/extract.py {market}\n"
                 "4. Follow prompts/batches/extract-HOW-TO.txt\n"
                 f"5. Then:  {PY_NAME} scripts/extract.py {market} --collect\n"
                 f"6. Then:  {PY_NAME} scripts/avatars.py {market}\n"
                 f"7. Check: {PY_NAME} scripts/verify.py {market} --n=12 --seed=0\n\n"
                 "Or, to skip all of that, set ANTHROPIC_API_KEY and run:\n"
                 f"   {PY_NAME} run.py {market} --api"))


if __name__ == "__main__":
    main()
