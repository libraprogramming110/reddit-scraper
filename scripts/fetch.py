"""Stage 2 -- pull every comment on every discovered thread. Arctic Shift only.

    py scripts/fetch.py <market> [--test] [--max-threads=N]

THE FINDING THAT SHAPES THIS FILE
Global Reddit comment keyword search does not exist, by any route. Re-verified 2026-08-23:
Arctic Shift `comments?body=` returns 400, `comments?subreddit=X&body=Y` returns 422, Reddit's
own search covers submissions only, and PullPush no longer serves scripts at all. So comments
cannot be found by keyword anywhere.

They are recovered STRUCTURALLY instead:
    discover.py finds the threads  ->  this file pulls EVERY comment in them  ->  filter locally

That is why this pulls whole trees rather than matching comments, and why most of what it
downloads is context that report.py will discard. That waste is the price of the only route
that works.

RUN TIME. The measured median thread has 3 comments (max 230), and each thread costs at least
one request at 2s pacing. Run time therefore scales with thread COUNT, not comment count:
budget roughly 40 minutes for 20k comments and up to 2 hours for 60k. It is resumable -- every
response is cached to out/<market>/raw/, so an interrupted run costs nothing to restart.
"""

import datetime as dt
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C  # noqa: E402

AS = "https://arctic-shift.photon-reddit.com/api/{path}/search?{qs}"
PAGE = 100


def page_through(path, base_params, cap_pages=30):
    """Page forward through Arctic Shift using created_utc as the cursor."""
    got, cursor, pages = {}, base_params.get("after"), 0
    while pages < cap_pages:
        params = dict(base_params, limit=PAGE, sort="asc")
        if cursor:
            params["after"] = cursor
        data = C.fetch(AS.format(path=path, qs=C.q(params)), "arctic")
        pages += 1
        if not data:
            break
        new, newest = 0, None
        for it in data:
            ts = C.ts_of(it)
            if ts and (newest is None or ts > newest):
                newest = ts
            if it.get("id") and it["id"] not in got:
                it["source"] = "arctic"
                got[it["id"]] = it
                new += 1
        if new == 0 or newest is None or len(data) < PAGE:
            break
        cursor = newest + 1
    return got


def write_jsonl(name, rows, quiet=False):
    """One JSON object per line.

    The original wrote a single fetched.json, which reached 153 MB on a one-brand corpus
    and was then loaded whole with json.loads. A topic corpus runs several times larger and
    this has to survive on a machine whose RAM is unknown, so the corpus streams instead.

    Written to a temp file and moved into place, so an interrupted checkpoint cannot
    leave a half-written corpus that later stages would read as complete.
    """
    path = C.out_dir() / name
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    tmp.replace(path)
    if not quiet:
        print(f"  wrote {path.name}  ({len(rows)} rows, "
              f"{path.stat().st_size / 1e6:.1f} MB)")


def main():
    args = sys.argv[1:]
    market = C.market_arg(args, "fetch.py")
    C.load_market(market)

    # threads.jsonl is a compact index (2 MB) written by discover.py. discovery.json is
    # 210 MB on this market and loading it here would put the whole submission set in
    # RAM for no reason -- on a machine whose memory is unknown.
    tpath = C.out_dir() / "threads.jsonl"
    if not tpath.exists():
        print(f"run first:  {C.PY} scripts/discover.py {market}")
        sys.exit(1)
    index = [json.loads(ln) for ln in
             tpath.read_text(encoding="utf-8").splitlines() if ln.strip()]

    # --only-subs lets a specific set of subreddits be topped up regardless of thread
    # size. This exists to correct a bias that biggest-first CREATES: Q&A subreddits
    # (r/AskDocs, r/pediatrics, r/endocrinology) have small threads -- often one answer --
    # so they lose every time on comment count, and the first run pulled just 37 comments
    # from them. That material turned out to be the most valuable in the corpus: a
    # radiologist's mock bone-age report, and the "he still has a lot of growing to do,
    # don't worry about it" dismissal that the whole market turns on.
    only = None
    for a in args:
        if a.startswith("--only-subs="):
            only = {s.strip().lower() for s in a.split("=", 1)[1].split(",") if s.strip()}
    # A top-up run writes to its OWN file. Writing to comments.jsonl would clobber the
    # main corpus, since each checkpoint rewrites the whole file. report.py reads every
    # comments*.jsonl and dedupes by id, so the pieces merge for free.
    out_name = "comments.jsonl"
    if only:
        before = len(index)
        index = [r for r in index if (r.get("subreddit") or "").lower() in only]
        tag = "-".join(sorted(only))[:40]
        out_name = f"comments-topup-{tag}.jsonl"
        print(f"--only-subs: {len(index):,} of {before:,} threads "
              f"from {len(only)} subreddit(s)")
        print(f"  writing to {out_name} (the main corpus is left untouched)\n")

    # BIGGEST THREADS FIRST. This is the single most important line in the file.
    # Measured on this market: 12,448 threads hold 115,717 comments, but the median
    # thread has only 3 -- so most requests buy almost nothing. Each thread costs one
    # request regardless of size, so fetching in descending size order means stopping
    # at ANY point leaves the best available corpus rather than an arbitrary slice.
    #   all 12,448 threads = 10.4h for 100% of comments
    #   top  3,139 threads =  2.6h for  80%
    #   top  1,453 threads =  1.2h for  60%
    index.sort(key=lambda r: -(r.get("num_comments") or 0))

    cap = None
    for a in args:
        if a.startswith("--max-threads="):
            cap = int(a.split("=")[1])
    if "--test" in args:
        cap = 10

    total_avail = len(index)
    if cap:
        index = index[:cap]

    threads = [r["id"] for r in index]
    expected = sum(r.get("num_comments") or 0 for r in index)
    est_h = len(threads) * 3 / 3600

    print(f"pulling comment trees for {len(threads):,} of {total_avail:,} threads")
    print(f"  expected ~{expected:,} comments, ~{est_h:.1f}h at 3s pacing")
    print("  cached responses are free on re-run\n")
    if cap and cap < total_avail:
        # Stated, never silent. A truncated corpus that reports itself as complete is
        # the easiest way to ship a confidently wrong deliverable.
        print(f"  NOTE: capped at the {cap:,} LARGEST threads. This corpus is a")
        print(f"        deliberate subset, not everything available. Re-run with a")
        print(f"        higher --max-threads to extend it; finished work is cached.\n")

    trees, empty = {}, 0
    for i, tid in enumerate(threads, 1):
        got = page_through("comments", {"link_id": tid})
        if not got:
            empty += 1
        for cid, c in got.items():
            c["from_thread"] = tid
            trees[cid] = c
        if i % 25 == 0 or i == len(threads):
            print(f"  {i}/{len(threads)} threads -> {len(trees)} comments "
                  f"({empty} empty)")
        # Checkpoint. Learned the hard way: this originally wrote only on completion,
        # so a run stopped at thread 100 of 1200 left 21,059 comments in memory and
        # nothing on disk. The raw cache made re-fetching cheap, but "cheap" is not
        # "free" and an interrupted run should still leave a USABLE corpus, not just a
        # fast restart. Every 100 threads is a few seconds of I/O against hours of work.
        if i % 100 == 0 and trees:
            write_jsonl(out_name, list(trees.values()), quiet=True)

    if not trees:
        print("\nNo comments retrieved. Arctic Shift may be down; nothing written.")
        sys.exit(1)

    print()
    write_jsonl(out_name, list(trees.values()))
    write_jsonl("posts.jsonl", index)
    C.save("fetch-meta.json", {
        "market": market,
        "threads_available": total_avail,
        "threads_requested": len(threads),
        "threads_capped": bool(cap),
        "threads_empty": empty,
        "comments": len(trees),
        "expected_comments": expected,
    })

    # --- assertions worth failing on ---
    per_thread = {}
    for c in trees.values():
        per_thread[c["from_thread"]] = per_thread.get(c["from_thread"], 0) + 1
    biggest = max(per_thread.values()) if per_thread else 0
    share = biggest / len(trees) if trees else 0
    newest = max((C.ts_of(c) or 0) for c in trees.values())

    print("\n" + "=" * 60)
    print(f"comments        {len(trees)}")
    print(f"threads         {len(threads)} requested, {empty} returned nothing")
    print(f"largest thread  {biggest} comments ({share:.0%} of corpus)")
    print(f"newest comment  {dt.datetime.fromtimestamp(newest, dt.UTC):%Y-%m-%d}")
    if share > 0.4:
        # Any percentage taken over this corpus would really be a statement about one
        # thread. Flagged here so it cannot be mistaken for a market-wide finding.
        print("\nWARNING: one thread dominates the corpus. Treat aggregate")
        print("         percentages as describing that thread, not the market.")
    print("=" * 60)

    # --max-threads decides HOW MUCH OF THE MARKET was read, and it was recorded
    # nowhere. The shipped <market> corpus is 1,805 of 12,448 discovered threads --
    # 14.5% -- and nothing in the run said so afterwards. That is the same failure as
    # the unrecorded --min=5 and --top=600: a parameter that changes the answer, living
    # only in whoever typed it. --only-subs matters for the same reason: it makes the
    # output a deliberate slice, and a slice that does not announce itself reads as a
    # census.
    C.record_run("fetch", max_threads=cap, only_subs=sorted(only) if only else None,
                 threads_requested=len(threads), threads_available=total_avail,
                 comments=len(trees), empty_threads=empty,
                 expected_comments=expected, out_file=out_name,
                 largest_thread_share=round(share, 3))
    print(f"NEXT:  {C.PY} scripts/report.py {market}")


if __name__ == "__main__":
    main()
