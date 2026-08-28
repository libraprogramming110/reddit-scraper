"""Export a slice of the corpus, sized to fit one paste.

    py scripts/export.py <market> --speaker=parent_of_child --limit=400
    py scripts/export.py <market> --tier=clinical --contains="bone age"
    py scripts/export.py <market> --source=extracted --format=csv

WHY THIS EXISTS
The avatars answer the question I chose to ask. This exists so the client can ask a different
one -- objections for ad copy, misconceptions to correct, trigger moments to open an ad with,
a phrase bank -- without waiting for me.

"Just export it and paste it into Claude" does not work unaided: relevant.csv is roughly
1.8 million tokens against a chat window of about 400,000. So this filters first, and says
plainly when a slice is still too big rather than quietly cutting it off.

THE RULE THAT MATTERS
comment_id and permalink are in EVERY format, always. The whole guarantee of this pipeline is
that a quote can be traced back to a real comment. The moment text leaves here without its
link, a model can invent quotes back at you and nothing catches it.
"""

import csv
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C  # noqa: E402
import llm  # noqa: E402

SOURCES = {
    "relevant":  "relevant.csv",    # everything past the word filter
    "relevant2": "relevant2.csv",   # everything past the AI filter
    "extracted": "extracted.csv",   # structured research fields
    "quotes":    "quotes.csv",      # the quotes used in avatars
}
REQUIRED = ("comment_id", "permalink")


def body_of(row):
    return row.get("body") or row.get("quote") or row.get("verbatim") or ""


def speaker_of(row):
    return row.get("speaker_llm") or row.get("speaker") or ""


def balanced(rows, n):
    """Round-robin across speakers so the biggest group cannot crowd out the rest."""
    import collections
    buckets = collections.defaultdict(list)
    for r in rows:
        buckets[speaker_of(r) or "other"].append(r)
    order = sorted(buckets, key=lambda k: len(buckets[k]))   # rarest first
    out, i = [], 0
    while len(out) < n and any(buckets[k] for k in order):
        k = order[i % len(order)]
        if buckets[k]:
            out.append(buckets[k].pop(0))
        i += 1
    return out


def as_markdown(rows, market, filters):
    lines = [f"# Reddit corpus — {market}", ""]
    if filters:
        lines += [f"Filtered by: {filters}", ""]
    lines += [f"{len(rows)} comments. Every one has a link back to the original.",
              "Quotes taken from this must keep their link, or they cannot be checked.",
              "", "---", ""]
    for r in rows:
        lines += [body_of(r).strip(), ""]
        lines += [f"— r/{r.get('subreddit','')} · {r.get('date','')} · "
                  f"{speaker_of(r) or 'unknown'} · `{r.get('comment_id','')}` · "
                  f"{r.get('permalink','')}", ""]
    return "\n".join(lines)


def main():
    args = sys.argv[1:]
    market = next((a for a in args if not a.startswith("-")), None)
    if not market:
        print(__doc__.strip().split("\n\n")[1])
        print("\nmarkets:", ", ".join(sorted(
            p.stem for p in (Path(__file__).resolve().parent.parent / "markets")
            .glob("*.json"))))
        sys.exit(1)

    opt = {}
    for a in args:
        if a.startswith("--") and "=" in a:
            k, v = a[2:].split("=", 1)
            opt[k] = v
        elif a.startswith("--"):
            opt[a[2:]] = True

    C.load_market(market)
    source = opt.get("source", "relevant")
    if source not in SOURCES:
        print(f"--source must be one of: {', '.join(SOURCES)}")
        sys.exit(1)
    path = C.out_dir() / SOURCES[source]
    if not path.exists():
        print(f"{path.name} does not exist yet. Run the pipeline first:")
        print(f"  {C.PY} run.py {market}")
        sys.exit(1)

    with open(path, encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    total = len(rows)

    missing = [c for c in REQUIRED if rows and c not in rows[0]]
    if missing:
        # Refuse rather than emit ungrounded text. This is the one hard rule.
        print(f"{path.name} has no {', '.join(missing)} column, so an export from it could")
        print("not be traced back to Reddit. Refusing to write it.")
        sys.exit(1)

    desc = []
    if opt.get("speaker"):
        rows = [r for r in rows if speaker_of(r) == opt["speaker"]]
        desc.append(f"speaker={opt['speaker']}")
    if opt.get("tier"):
        rows = [r for r in rows if (r.get("tier") or "") == opt["tier"]]
        desc.append(f"tier={opt['tier']}")
    if opt.get("subreddit"):
        want = opt["subreddit"].lower()
        rows = [r for r in rows if (r.get("subreddit") or "").lower() == want]
        desc.append(f"r/{opt['subreddit']}")
    if opt.get("contains"):
        q = opt["contains"].lower()
        rows = [r for r in rows if q in body_of(r).lower()]
        desc.append(f'contains "{opt["contains"]}"')

    matched = len(rows)
    if not matched:
        print(f"Nothing matched. {total:,} rows in {path.name}, 0 after filtering.")
        print("Try a broader --contains, or drop a filter.")
        sys.exit(1)

    limit = int(opt.get("limit", 0) or 0)
    if limit and matched > limit:
        rows = balanced(rows, limit) if opt.get("balanced") else rows[:limit]
        # Said out loud, every time. A truncated export that looks complete is how a
        # sample gets mistaken for the whole picture.
        print(f"NOTE: {matched:,} matched, exporting {len(rows):,}"
              f"{' (balanced across speakers)' if opt.get('balanced') else ' (first N)'}.")
        print(f"      {matched - len(rows):,} rows were left out.")

    fmt = opt.get("format", "md")
    stem = "-".join(["export", source] + [d.split("=")[-1].strip('"').replace("/", "")
                                          for d in desc])[:60] or "export"
    out = C.out_dir() / f"{stem}.{ 'md' if fmt=='md' else fmt }"

    if fmt == "md":
        text = as_markdown(rows, market, " · ".join(desc))
        out.write_text(text, encoding="utf-8")
        size = len(text)
    elif fmt == "csv":
        fields = list(rows[0].keys())
        with open(out, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
        size = out.stat().st_size
    elif fmt == "jsonl":
        with open(out, "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        size = out.stat().st_size
    else:
        print("--format must be md, csv or jsonl")
        sys.exit(1)

    print(f"\nwrote {out.name}  ({len(rows):,} rows, {size/1000:.0f}k characters)")

    # One paste is roughly llm.BATCH_CHARS. Say so rather than let it fail on paste.
    if size > llm.BATCH_CHARS:
        n = -(-size // llm.BATCH_CHARS)
        print(f"\nThis is about {n} chat windows' worth. To fit one paste, narrow it:")
        print(f"  --limit={max(50, int(len(rows) / n))}   or add --speaker= / --tier= /"
              " --contains=")
    else:
        print("Fits in a single paste into Claude or ChatGPT.")
    print("Every row carries its comment_id and permalink — keep them with any quote you use.")


if __name__ == "__main__":
    main()
