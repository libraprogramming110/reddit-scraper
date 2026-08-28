"""Independent grounding check -- re-fetch quoted comments FROM THE ARCHIVE and re-test.

    py scripts/verify.py <market> [--n=12] [--all] [--seed=N]

WHY THIS EXISTS, AND WHY IT IS NOT THE SAME AS THE VERBATIM CHECK IN extract.py

extract.py proves a quote is an exact substring of the body WE ALREADY HOLD. That catches a
model that tidies or invents a quote, which is the failure the brief names. It cannot catch a
corpus that was mangled on the way in -- a bad decode, a truncation, a cache written wrong.
Both checks would pass on a corrupted body, because they are checking against it.

So this one throws the local corpus away. It re-fetches each comment by ID over the network
with the cache DISABLED, and re-runs the substring test against that fresh body. Passing means
the quote survives a round trip through a source that has never seen our pipeline.

WHAT IT CANNOT DO, said plainly rather than implied
Live reddit.com is not reachable from a script: its JSON API answers 403 and old.reddit serves
a bot wall. So "verified" here means verified against the archive, independently re-fetched --
the strongest proof available without a paid or non-commercial-licensed route. The permalink on
every quote is the check a human can make that a script cannot, and it is not blocked.
"""

import csv
import io
import random
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C  # noqa: E402

IDS = "https://arctic-shift.photon-reddit.com/api/comments/ids?ids={ids}"
BATCH = 25
QUOTE_FIELDS = ["emotional_phrase", "phrasing", "verbatim"]


def load_rows(market):
    p = C.out_dir() / "extracted.csv"
    if not p.exists():
        sys.exit(f"No {p}. Run the extract stage first.")
    with io.open(p, encoding="utf-8-sig", newline="") as fh:
        return [r for r in csv.DictReader(fh) if r.get("comment_id")]


def quotes_of(row):
    """Every non-empty quote fragment on a row, with the field it came from."""
    out = []
    for f in QUOTE_FIELDS:
        for part in str(row.get(f) or "").split("|"):
            part = part.strip()
            if part:
                out.append((f, part))
    return out


def refetch(ids):
    """Comment bodies by ID, straight from the archive. Cache deliberately bypassed."""
    bodies = {}
    for i in range(0, len(ids), BATCH):
        chunk = ids[i:i + BATCH]
        data = C.fetch(IDS.format(ids=",".join(chunk)), "arctic", use_cache=False)
        if data is None:
            print(f"    [dead page] {len(chunk)} id(s) could not be re-fetched")
            continue
        for it in data:
            if it.get("id"):
                bodies[it["id"]] = it.get("body") or ""
    return bodies


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        sys.exit(__doc__)
    market = args[0]
    C.load_market(market)

    n = 12
    do_all = "--all" in sys.argv
    seed = 0
    for a in sys.argv[1:]:
        if a.startswith("--n="):
            n = int(a.split("=", 1)[1])
        if a.startswith("--seed="):
            seed = int(a.split("=", 1)[1])

    rows = [r for r in load_rows(market) if quotes_of(r)]
    if not rows:
        sys.exit("No quotes to verify.")

    if do_all:
        sample = rows
    else:
        # Seeded so a stated result can be reproduced exactly by whoever reads the claim.
        random.Random(seed).shuffle(rows)
        sample = rows[:n]

    print(f"MARKET: {market}")
    print(f"Re-fetching {len(sample)} comment(s) by id, cache disabled.\n")

    bodies = refetch([r["comment_id"] for r in sample])

    ok = bad = missing = 0
    failures = []
    for r in sample:
        cid = r["comment_id"]
        fresh = bodies.get(cid)
        if fresh is None:
            missing += 1
            print(f"  ?  {cid}  not returned by the archive")
            continue
        # Same normalisation the pipeline applies before any matching. Comparing raw would
        # fail on curly apostrophes and HTML entities and look like a grounding failure.
        fresh_n = C.norm(fresh)
        row_ok = True
        for field, q in quotes_of(r):
            if C.norm(q) in fresh_n:
                ok += 1
            else:
                bad += 1
                row_ok = False
                failures.append((cid, field, q))
        print(f"  {'OK' if row_ok else 'FAIL'}  {cid}  r/{r.get('subreddit','?')}")

    print("\n" + "=" * 60)
    total = ok + bad
    print(f"  {ok}/{total} quote(s) matched the independently re-fetched comment")
    if missing:
        print(f"  {missing} comment(s) were not returned (deleted, or archive gap)")
    if bad:
        print(f"  {bad} FAILED -- these quotes are not grounded:")
        for cid, field, q in failures[:10]:
            print(f"     {cid} [{field}] {q[:70]}")
        print("=" * 60)
        sys.exit(1)
    print("  Every quote survived a round trip through the archive.")
    print("=" * 60)


if __name__ == "__main__":
    main()
