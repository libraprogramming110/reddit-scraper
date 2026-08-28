"""Stage 4 -- layer 2 of the relevance filter: an LLM reads what regex cannot.

    py scripts/relevance.py <market>            # write paste batches
    py scripts/relevance.py <market> --api      # run it automatically
    py scripts/relevance.py <market> --collect  # read pasted replies back in

WHY THIS STAGE EXISTS
Layer 1 (is_relevant in _common.py) is a regex requiring a topic word AND a person word.
It is free and removes most of the corpus, but it cannot read. Measured on live data, it
passed both of these:

  r/ottawa    "...the factory will be operational in three years... My son is neurodiverse"
  r/GachaFnaf "mine was eleven and he was turning twelve! ( he's short for his age )"

Both satisfy "topic AND person". Both are worthless. No regex fixes that; a model reading
the sentence does. Those two are the acceptance test for this stage.

WHAT THIS STAGE MAY NOT DO
It only LABELS rows that already exist in the corpus. It never writes, edits or invents a
comment. Every row keeps its permalink, so any label can be checked against the source.
"""

import collections
import csv
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C  # noqa: E402
import llm  # noqa: E402

STAGE = "relevance"
def valid_speakers():
    """The speaker labels this market accepts -- read from its config, never hardcoded.

    This was a literal set of the height market's four classes. Every other market's speakers were
    therefore unrecognised, and apply_labels() silently rewrites an unrecognised label to
    "other". A hair-loss market's taxonomy is sufferer / stylist / clinician / other_observer, so
    running it would have turned EVERY sufferer and EVERY stylist into "other" -- and
    since "other" is held back from clustering, it would have produced zero avatars while
    reporting a clean run.

    That is the README's "works on any market by editing one file" claim failing on the
    second market, and it is the third appearance of one shape: a class that exists in
    the config but cannot survive the code path below it. The first was `cousin` missing
    from relevance.person; the second was `other` being treated as a speaker group.
    Anything that enumerates speaker classes reads them from the config.
    """
    return set(C.cfg()["speaker"]) | {"other"}


def to_text(r):
    """One comment as the model sees it. The subreddit is DELIBERATELY not included.

    It used to be: `[id] r/endocrinology: <body>`. That one token wrecked the speaker
    label, which is the axis the whole avatar design turns on.

    Measured on the first the height market run: of 26 comments labelled `clinician`, 26 came from
    a clinical subreddit (19 from r/endocrinology alone) and ZERO matched this market's
    own `speaker.clinician` pattern -- no "as a doctor", no "my patients", nothing. 23 of
    them were rows the regex classifier had called `noise`, i.e. carrying no speaker
    signal at all. The model was not reading the comment; it was reading the subreddit
    name and inferring a profession from it. Knowing only the tier predicted the label
    66% of the time.

    The damage is not a wrong column. avatars.py partitions by speaker, so a speaker
    label that is really a subreddit label turns "cluster within speaker type" into
    "cluster within subreddit group" -- which is the tier system we already have, and not
    who is talking. It produced an avatar of 26 "clinicians" who were patients.

    A medical subreddit is mostly patients. Where someone posts is not who they are, so
    the model does not get to see it.
    """
    return f"[{r['comment_id']}] {r['body'][:1200]}"


def read_layer1_survivors():
    """relevant.csv, with its `speaker` column RECOMPUTED from the current config.

    That column is written once by report.py and then cached on disk. richest() balances
    the sample round-robin across it, so a stale value does not just mislabel a row -- it
    decides which rows the model ever sees.

    Found the hard way: widening the clinician pattern to accept "Pediatrician here."
    took the corpus from 3 matches to 21, but the sample did not change at all, because
    every downstream stage was still reading labels computed by the OLD pattern. A config
    edit that appears to work and changes nothing is the worst shape of failure this
    pipeline has; recomputing costs a second and removes it.
    """
    path = C.out_dir() / "relevant.csv"
    if not path.exists():
        return None
    with open(path, encoding="utf-8-sig") as f:
        rows = [r for r in csv.DictReader(f) if r.get("body")]
    stale = 0
    for r in rows:
        fresh = C.classify(r)
        stale += fresh != r.get("speaker")
        r["speaker"] = fresh
    if stale:
        print(f"note: {stale:,} of {len(rows):,} speaker labels differ from relevant.csv "
              f"and were recomputed from the current config\n")
    return rows


def speaker_of(row, prefer_llm=False):
    """Which speaker column to balance on.

    relevance.py runs BEFORE the model has spoken, so it can only balance on the regex
    guess. extract.py runs after, where `speaker_llm` exists and is the better label --
    passing prefer_llm keeps a stage from balancing on a column it has already improved
    on. Falls back, because relevant.csv has no speaker_llm at all.
    """
    if prefer_llm and row.get("speaker_llm"):
        return row["speaker_llm"]
    return row.get("speaker") or "noise"


def richest(rows, n, prefer_llm=False):
    """Keep the n most useful comments, balanced across speakers.

    Every comment costs the same to process but they are not worth the same. A
    two-word reply and a parent's 400-word account of a paediatrician visit are both
    one row; only one of them can carry an avatar.

    Ranked on length (a proxy for substance) and on carrying a speaker, then filled
    ROUND-ROBIN across speaker types. Without the round-robin the biggest group simply
    wins: parents and self-short outnumber clinicians ~1000:1 in this corpus, so a pure
    top-n by score would erase the clinical voice entirely -- the same starvation the
    biggest-first thread ordering caused, repeated one stage later.
    """
    if n <= 0 or n >= len(rows):
        return rows
    buckets = collections.defaultdict(list)
    for r in rows:
        buckets[speaker_of(r, prefer_llm)].append(r)
    for k in buckets:
        buckets[k].sort(key=lambda r: -len(r["body"]))

    # noise last: those passed the pattern filter but matched no speaker, so they are
    # the least certain rows in the set.
    order = sorted([k for k in buckets if k != "noise"],
                   key=lambda k: len(buckets[k])) + (["noise"] if "noise" in buckets else [])
    out, i = [], 0
    while len(out) < n and any(buckets[k] for k in order):
        k = order[i % len(order)]
        if buckets[k]:
            out.append(buckets[k].pop(0))
        i += 1
    return out


def corroborated_clinician(row):
    """Does this comment contain the commenter's OWN professional self-declaration?

    Backstop for the failure that made the first the height market avatars wrong: the model
    labelled 26 comments `clinician` and not one of them said anything like "as a
    doctor". The prompt now forbids inferring a profession, but a prompt is a request,
    not a guarantee, and this label is load-bearing -- avatars.py partitions by it.

    Uses the market's OWN speaker.clinician pattern, so a new market gets the same
    protection from the config it already writes.

    THE QUOTE EXCLUSION, and why it is not a nicety. Measured against 600 hand-labelled
    comments, the un-widened pattern matched exactly three rows and ALL THREE were wrong.
    The worst was a commenter quoting a news article:

        "... human growth hormone) : > As an endocrinologist focused on hormone-related
         conditions, Hirschhorn originally expected most of the variants ..."

    The declaration belongs to Hirschhorn, a third party in a quoted article. Corroborating
    on that is the exact defect this function exists to prevent -- a real quote attributed
    to a person who is not the speaker -- arriving through the guard itself.

    Reddit marks quotes with a leading `>`, but the archive strips newlines from bodies
    (this one is 2,586 characters with zero `\\n`), so the quote cannot be removed by
    line. Instead a match is rejected when a `>` appears just before it. Narrow and
    heuristic on purpose: it drops a corroboration rather than inventing one, which is
    the safe direction for a check that can only demote.
    """
    rx = dict(C.cfg()["_rx"]["speaker"]).get("clinician")
    if not rx:
        return False
    text = C.text_of(row)
    for m in rx.finditer(text):
        if ">" in text[max(0, m.start() - 12):m.start()]:
            continue        # someone else's words, quoted
        return True
    return False


def apply_labels(rows, labels):
    """Join model labels back onto the corpus, reporting anything that does not line up."""
    by_id = {r["comment_id"]: r for r in rows}
    seen, kept, dropped, bad = set(), [], 0, 0
    demoted = 0

    for lab in labels:
        cid = str(lab.get("id", "")).strip()
        if cid not in by_id:
            # A hallucinated or mangled id. Counted, never silently accepted.
            bad += 1
            continue
        if cid in seen:
            continue
        seen.add(cid)
        spk = lab.get("speaker")
        row = by_id[cid]
        if lab.get("relevant") is True:
            spk = spk if spk in valid_speakers() else "other"
            # An uncorroborated `clinician` becomes `other`, never silently. `other` is
            # held back from clustering, so a doubtful label costs one row rather than
            # inventing a person.
            if spk == "clinician" and not corroborated_clinician(row):
                spk, demoted = "other", demoted + 1
            row["speaker_llm"] = spk
            kept.append(row)
        else:
            dropped += 1

    missing = [cid for cid in by_id if cid not in seen]
    return kept, dropped, bad, missing, demoted


def main():
    args = sys.argv[1:]
    market = C.market_arg(args, "relevance.py")
    C.load_market(market)

    rows = read_layer1_survivors()
    if not rows:
        print(f"no relevant.csv. run:  {C.PY} scripts/report.py {market}")
        sys.exit(1)

    top = 0
    for a in args:
        if a.startswith("--top="):
            top = int(a.split("=")[1])

    # --top= decides WHICH 600 of 13,912 comments the model ever sees, and it used to
    # live only in whoever typed it. Get it wrong on --collect and richest() returns a
    # different subset than the one the batches were written from, so labels are joined
    # onto rows that were never asked about -- silently, because every id still validates
    # against the corpus. The batch-writing run now records it and --collect reads it
    # back, so the two cannot drift apart by being forgotten.
    if "--collect" in args:
        remembered = C.run_params("relevance").get("top", 0)
        if top and remembered and top != remembered:
            print(f"--top={top} does not match the value the batches were written with "
                  f"(--top={remembered}).")
            print("Those batches were built from a different subset of the corpus. Use")
            print(f"  --top={remembered}  or re-write the batches before collecting.")
            sys.exit(1)
        if not top and remembered:
            top = remembered
            print(f"--top={top} recovered from run-manifest.json (the value the batches "
                  f"were written with)\n")

    if top:
        before = len(rows)
        rows = richest(rows, top)
        # Said out loud. A subset that reports itself as the whole corpus is the
        # quickest way to overstate how much research is behind an avatar.
        print(f"--top={top}: processing {len(rows):,} of {before:,} filtered comments,")
        print("  chosen by length and balanced across speaker types (not a random sample)")
        print("  speaker mix:", dict(collections.Counter(
            r.get("speaker") or "noise" for r in rows)), "\n")

    template = C.prompt_for("relevance").read_text(encoding="utf-8")
    batches = llm.batch_rows(rows, to_text)
    # `writing` only on the path that actually produces files to paste; --collect and
    # --api are never blocked by the paste-count ceiling.
    writing = not ("--collect" in args or "--api" in args or "--force" in args)
    llm.report_batches(STAGE, batches, rows, writing=writing, market=market)

    if "--collect" in args:
        labels = llm.read_paste_replies(STAGE)
        if not labels:
            print("No replies found in prompts/batches/replies/.")
            sys.exit(1)
    elif "--api" in args:
        labels = []
        for i, batch in enumerate(batches, 1):
            body = "\n".join(to_text(r) for r in batch)
            prompt = (template.replace("{{BATCH}}", body)
                      .replace("{{N}}", str(i)).replace("{{TOTAL}}", str(len(batches))))
            print(f"  batch {i}/{len(batches)} ({len(batch)} rows)")
            got = llm.parse_json_rows(llm.call_api(prompt))
            if not got:
                print("    returned nothing usable -- continuing, will show as missing")
            labels.extend(got)
    else:
        d, paths = llm.write_paste_batches(STAGE, template, batches, to_text)
        # Recorded here, at the only moment the value is known for certain.
        C.record_run("relevance", top=top, rows_in=len(rows), batches=len(paths),
                     prompt=C.prompt_for("relevance").name)
        print(f"\nwrote {len(paths)} batch files to {d}")
        print(f"read {d / (STAGE + '-HOW-TO.txt')}")
        print(f"then: {C.PY} scripts/relevance.py {market} --collect")
        return

    kept, dropped, bad, missing, demoted = apply_labels(rows, labels)

    print("\n" + "=" * 60)
    print(f"layer 1 in      {len(rows)}")
    print(f"layer 2 kept    {len(kept)}  ({len(kept)/max(len(rows),1):.0%})")
    print(f"layer 2 dropped {dropped}")
    if bad:
        print(f"unknown ids     {bad}  <- model returned ids not in the batch")
    if missing:
        print(f"NOT LABELLED    {len(missing)}  <- no verdict returned; re-run those")
        print("                these are excluded, not assumed relevant")
    if demoted:
        print(f"clinician->other {demoted}  <- claimed a profession the comment never states")
    print("speaker (llm) :", dict(collections.Counter(
        r.get("speaker_llm") for r in kept)))
    agree = sum(1 for r in kept if r.get("speaker") == r.get("speaker_llm"))
    print(f"regex vs llm speaker agreement: {agree}/{len(kept)}"
          f" ({agree/max(len(kept),1):.0%})")
    print("=" * 60)

    C.record_run("relevance-collect", top=top, rows_in=len(rows), kept=len(kept),
                 dropped=dropped, unknown_ids=bad, not_labelled=len(missing),
                 clinician_demoted=demoted,
                 speakers=dict(collections.Counter(r.get("speaker_llm") for r in kept)),
                 regex_llm_agreement=f"{agree}/{len(kept)}")

    # Reconcile asked-vs-returned, and STOP on a shortfall. extract.py already does this;
    # this stage only printed "NOT LABELLED n" and carried on, which is the same shape of
    # warning that was walked past once already and then written into a deliverable as a
    # deliberate cap it never was.
    #
    # It is worse here than there. An unlabelled row is dropped, and the rows a model
    # skips are not a random sample -- long, dense, awkward comments are the ones that get
    # omitted, and those are disproportionately the clinicians. This pipeline has already
    # lost the clinical voice once, silently, by a sampling accident nobody was told about.
    # Losing it again to an unread line of output is not a risk worth carrying.
    if missing:
        ids = ", ".join(missing[:6]) + (" ..." if len(missing) > 6 else "")
        held = llm.locate(missing, batches, "relevance")
        print("\n" + "!" * 60)
        print(f"INCOMPLETE: {len(missing)} of {len(rows)} rows came back with no verdict.")
        print(f"  {ids}")
        if held:
            print("\nThey are in:  " + ",  ".join(held))
        print("\nThey are excluded, not assumed relevant. Re-run the batches holding them")
        print("and collect again -- answered batches are re-read from disk, so nothing is")
        print("repeated:")
        print(f"    {C.PY} scripts/relevance.py {market} --collect")
        print("\nContinuing would drop them from the corpus without saying which voice")
        print("they belonged to.")
        print("!" * 60)
        sys.exit(1)

    # Written only after the shortfall check above. Writing first and exiting second
    # leaves a relevant2.csv short by however many rows the model skipped, and nothing
    # downstream can tell a short corpus from a small one.
    out = C.out_dir() / "relevant2.csv"
    fields = list(rows[0].keys())
    if "speaker_llm" not in fields:
        fields.append("speaker_llm")
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(kept)
    print(f"wrote {out.name}")


if __name__ == "__main__":
    main()
