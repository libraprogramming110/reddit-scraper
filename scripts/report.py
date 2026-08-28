"""Stage 3 -- merge the corpus, filter it, and emit CSVs + stats.

    py scripts/report.py <market>

Deliberately does NOT judge sentiment or invent themes. It emits a relevance-filtered,
speaker-classified corpus with a real permalink on every row, plus a stratified sample
for a human read. Mechanical work stays mechanical; judgement happens downstream in
relevance.py / extract.py / avatars.py, where it is traceable to a comment id.

WHY THIS STREAMS INSTEAD OF LOADING THE CORPUS
Measured on a partial run: comments.jsonl at 51 MB became 194 MB of Python objects --
a 3.8x blow-up -- and this script then built several more copies (a rows list holding a
second copy of every body, a children map, a conversations list). Projected to a full
corpus that is well over a gigabyte, on a machine with ~1.5 GB free.

So it makes two cheap passes over the file instead of one expensive one:
  pass 1  decide relevance, write corpus.csv straight to disk, keep only ids
  pass 2  load bodies ONLY for relevant comments and their direct replies
Nothing else is ever held in memory at full size.
"""

import collections
import csv
import datetime as dt
import json
import random
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C  # noqa: E402

CORPUS_FIELDS = ["subreddit", "tier", "date", "relevant", "speaker", "thread_id",
                 "comment_id", "parent_id", "permalink", "body"]


def iso(ts):
    return dt.datetime.fromtimestamp(ts, dt.UTC).strftime("%Y-%m-%d") if ts else ""


def permalink(it, kind="comment"):
    if it.get("permalink"):
        p = it["permalink"]
        return p if p.startswith("http") else f"https://reddit.com{p}"
    sub, cid = it.get("subreddit"), it.get("id")
    lid = (it.get("link_id") or it.get("from_thread") or "").replace("t3_", "")
    if kind == "comment" and sub and lid and cid:
        return f"https://reddit.com/r/{sub}/comments/{lid}/_/{cid}"
    if sub and cid:
        return f"https://reddit.com/r/{sub}/comments/{cid}"
    return ""


def stream_jsonl(name):
    """Yield one record at a time from a file, or from a glob. Never builds a list.

    A glob matters here: fetch.py writes the main corpus to comments.jsonl and any
    targeted top-up to comments-topup-<subs>.jsonl, so that a second run cannot clobber
    the first. Reading `comments*.jsonl` merges them, and the caller dedupes by id.
    """
    paths = (sorted(C.out_dir().glob(name)) if any(ch in name for ch in "*?")
             else [C.out_dir() / name])
    for path in paths:
        if not path.exists():
            continue
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        yield json.loads(line)
                    except json.JSONDecodeError:
                        # A checkpoint interrupted mid-write can leave one broken last
                        # line. Skip it rather than lose the corpus to one bad record.
                        #
                        # But COUNT it. The comment says "one broken last line"; the code
                        # permits unlimited, so a truncated or half-copied file would lose
                        # rows in total silence. Zero today on this corpus -- and "zero
                        # today, unbounded by construction" is the shape of every defect
                        # found in this pipeline.
                        BAD_LINES[path.name] += 1
                        continue


# Filled by stream_jsonl(); reported by main(). Module state because the generator is
# consumed lazily inside a csv writer loop and has nowhere to return a tally to.
BAD_LINES = collections.Counter()


def row_of(c, body, rel, speaker):
    sub = c.get("subreddit") or ""
    return {
        "subreddit": sub,
        "tier": C.tier_of(sub),
        "date": iso(C.ts_of(c)),
        "relevant": int(rel),
        "speaker": speaker,
        "thread_id": (c.get("link_id") or c.get("from_thread") or "").replace("t3_", ""),
        "comment_id": c.get("id") or "",
        "parent_id": c.get("parent_id") or "",
        "permalink": permalink(c),
        "body": body,
    }


def main():
    market = C.market_arg(sys.argv[1:], "report.py")
    C.load_market(market)
    out = C.out_dir()

    if not any(out.glob("comments*.jsonl")):
        print(f"no corpus. run:  {C.PY} scripts/fetch.py {market}")
        sys.exit(1)

    # ---------------- pass 1: classify + write corpus.csv, keep only ids -------------
    stats = collections.Counter()
    months = collections.Counter()
    tier_counts = collections.defaultdict(collections.Counter)
    per_thread = collections.Counter()
    sub_counts = collections.Counter()
    speakers = collections.Counter()

    relevant_ids = set()
    parent_of = {}          # comment_id -> parent comment_id (t1_ only)
    seen, seen_bodies = set(), set()
    n_rows = 0

    with open(out / "corpus.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=CORPUS_FIELDS)
        w.writeheader()
        for c in stream_jsonl("comments*.jsonl"):
            cid = c.get("id")
            if not cid:
                stats["no_id"] += 1
                continue
            if cid in seen:
                # Not a fault -- comments.jsonl and the comments-topup-*.jsonl files
                # legitimately overlap. But it is the ONLY number that says how much a
                # top-up re-fetched versus added, which matters when topping up a
                # subreddit is the repair strategy. It was skipped uncounted; 502 rows
                # on the shipped corpus.
                stats["duplicate_id"] += 1
                continue
            seen.add(cid)


            body = C.norm(c.get("body") or "")
            if body in ("[deleted]", "[removed]", ""):
                stats["deleted_or_empty"] += 1
                continue
            if not C.in_window(c):
                stats["out_of_window"] += 1
                continue

            # Exact-duplicate suppression, AFTER the deleted/empty check. Placing it
            # before that check made every "[deleted]" body look like one duplicate and
            # reported deleted_or_empty as 3 when the true figure was 4,656 -- a stat
            # that is quietly, confidently wrong. Catches automod boilerplate (175
            # identical rows in one subreddit), copy-pasted advice and crossposts.
            fp = hash(body[:400])
            if fp in seen_bodies:
                stats["duplicate_body"] += 1
                continue
            seen_bodies.add(fp)

            rel = C.is_relevant(c)
            speaker = C.classify(c) if rel else ""
            r = row_of(c, body, rel, speaker)
            w.writerow(r)
            n_rows += 1

            stats["relevant" if rel else "filtered_out"] += 1
            if r["date"]:
                months[r["date"][:7]] += 1
            tier_counts[r["tier"]][speaker or "filtered"] += 1
            if r["thread_id"]:
                per_thread[r["thread_id"]] += 1
            if rel:
                relevant_ids.add(cid)
                sub_counts[r["subreddit"]] += 1
                speakers[speaker] += 1
            pid = (c.get("parent_id") or "")
            if pid.startswith("t1_"):
                parent_of[cid] = pid[3:]

    if not n_rows:
        print("corpus contained no usable comments. Nothing written.")
        sys.exit(1)

    # Direct replies TO a relevant comment are worth keeping: objections and emotional
    # escalation live in the replies, not the root. Ids only at this stage.
    children = collections.defaultdict(list)
    for cid, pid in parent_of.items():
        if pid in relevant_ids:
            children[pid].append(cid)
    wanted = relevant_ids | {c for kids in children.values() for c in kids}

    # ---------------- pass 2: load bodies for the wanted ids only -------------------
    keep = {}
    for c in stream_jsonl("comments*.jsonl"):
        cid = c.get("id")
        if cid in wanted and cid not in keep:
            body = C.norm(c.get("body") or "")
            if body in ("[deleted]", "[removed]", ""):
                continue
            rel = cid in relevant_ids
            keep[cid] = row_of(c, body, rel, C.classify(c) if rel else "")

    rel_rows = [keep[i] for i in relevant_ids if i in keep]
    rel_rows.sort(key=lambda r: r["date"], reverse=True)

    with open(out / "relevant.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=CORPUS_FIELDS)
        w.writeheader()
        w.writerows(rel_rows)

    # threads.csv from the compact index, not from the 210 MB discovery.json
    trows = []
    for p in stream_jsonl("threads.jsonl"):
        trows.append({
            "subreddit": p.get("subreddit") or "",
            "tier": C.tier_of(p.get("subreddit")),
            "date": iso(p.get("created_utc")),
            "num_comments": p.get("num_comments") or 0,
            "title": p.get("title") or "",
            "permalink": f"https://reddit.com/r/{p.get('subreddit')}/comments/{p.get('id')}",
        })
    if trows:
        trows.sort(key=lambda r: -r["num_comments"])
        with open(out / "threads.csv", "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=list(trows[0].keys()))
            w.writeheader()
            w.writerows(trows)

    with open(out / "subreddits.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["subreddit", "tier", "relevant_comments"])
        for s, n in sub_counts.most_common():
            w.writerow([s, C.tier_of(s), n])

    # conversations: each relevant comment plus the exchange it provoked
    convos = []
    for r in rel_rows:
        kids = [keep[k] for k in children.get(r["comment_id"], []) if k in keep]
        convos.append({
            "comment": {k: r[k] for k in
                        ("subreddit", "date", "speaker", "body", "permalink")},
            "tier": r["tier"],
            "speaker": r["speaker"],
            "reply_count": len(kids),
            "replies": [{k: x[k] for k in
                         ("subreddit", "date", "speaker", "body", "permalink")}
                        for x in kids[:12]],
        })
    C.save("conversations.json", convos)

    # stratified sample for a human read, by speaker -- the axis avatars use
    random.seed(23)
    with open(out / "_sample.md", "w", encoding="utf-8") as f:
        for spk in sorted({r["speaker"] for r in rel_rows if r["speaker"]}):
            pool = [r for r in rel_rows if r["speaker"] == spk and len(r["body"]) > 80]
            picks = random.sample(pool, min(30, len(pool)))
            f.write(f"\n\n## SPEAKER: {spk}  (pool={len(pool)}, shown={len(picks)})\n")
            for r in picks:
                f.write(f"\n- [{r['date']}] r/{r['subreddit']} — {r['permalink']}\n"
                        f"  {r['body'][:700]}\n")

    top_threads = per_thread.most_common(5)
    dominance = (top_threads[0][1] / n_rows) if top_threads else 0
    recent = sum(1 for m in months if m >= "2025-06")

    print("=" * 60)
    print(f"corpus comments      {n_rows:,}")
    print(f"  pass layer 1       {len(rel_rows):,}  ({len(rel_rows)/n_rows:.0%})")
    print(f"  + their replies    {len(keep) - len(rel_rows):,} kept for context")
    print(f"deleted/empty        {stats['deleted_or_empty']:,}")
    print(f"out of window        {stats['out_of_window']:,}")
    if stats["duplicate_id"]:
        print(f"duplicate id         {stats['duplicate_id']:,}  "
              f"(same comment in more than one file -- top-up overlap, not a fault)")
    if stats["no_id"]:
        print(f"NO ID                {stats['no_id']:,}  <- rows with no comment id")
    if BAD_LINES:
        bad = sum(BAD_LINES.values())
        print(f"UNREADABLE LINES     {bad:,}  <- could not be parsed as JSON:")
        for fn, n in BAD_LINES.most_common():
            print(f"                       {n:,} in {fn}")
        print("                     A truncated file loses rows here. Check the file"
              " before trusting this corpus.")
    print(f"subreddits           {len(sub_counts)}")
    print(f"\nlargest thread       {top_threads[0][1] if top_threads else 0} comments "
          f"({dominance:.0%} of corpus)")
    if dominance > 0.4:
        print("  WARNING: one thread dominates. Any percentage over this corpus is")
        print("           really a statement about that thread, not the market.")
    print("speaker mix       :", dict(speakers))
    print("by tier           :", {k: sum(v.values()) for k, v in tier_counts.items()})

    C.save("stats.json", {
        "market": market,
        "totals": dict(stats),
        "comments": n_rows,
        "relevant": len(rel_rows),
        "replies_kept": len(keep) - len(rel_rows),
        "months_with_data": recent,
        "subreddits": len(sub_counts),
        "speaker_mix": dict(speakers),
        "by_tier": {k: dict(v) for k, v in tier_counts.items()},
        "by_month": dict(sorted(months.items())),
        "top_subreddits": sub_counts.most_common(40),
        "top_threads": top_threads,
        "largest_thread_share": round(dominance, 3),
    })
    print("=" * 60)
    print("wrote corpus.csv, relevant.csv, threads.csv, subreddits.csv, "
          "conversations.json, stats.json, _sample.md")
    C.record_run("report", comments=n_rows, relevant=len(rel_rows),
                 duplicate_id=stats["duplicate_id"], no_id=stats["no_id"],
                 unreadable_lines=sum(BAD_LINES.values()),
                 replies_kept=len(keep) - len(rel_rows),
                 subreddits=len(sub_counts),
                 out_of_window=stats["out_of_window"],
                 largest_thread_share=round(dominance, 3))
    print(f"NEXT:  {C.PY} scripts/relevance.py {market}")


if __name__ == "__main__":
    main()
