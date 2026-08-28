"""Stage 5 -- extract structured research material from the filtered corpus.

    py scripts/extract.py <market>            # write paste batches
    py scripts/extract.py <market> --api      # run it automatically
    py scripts/extract.py <market> --collect  # read pasted replies back in

Emits extracted.csv: one row per comment, every row carrying its comment_id and permalink.

THE VERBATIM GUARANTEE
Three fields must be exact substrings of the source comment: emotional_phrase, phrasing,
verbatim. This script CHECKS that, per row, rather than trusting it. A model that polishes
a quote, merges two sentences, or invents a plausible one gets that field blanked and
counted in a report at the end.

That check is the whole deliverable. The brief's stated failure condition is "a beautiful
customer avatar based on hallucinated Reddit quotes", and the only defence that actually
works is verifying every quote against text we already hold.
"""

import collections
import csv
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C  # noqa: E402
import llm  # noqa: E402
# richest() is the sampler relevance.py already uses -- same round-robin across speaker
# types, so the clinical voice is not starved by parents outnumbering it ~1000:1. Imported
# rather than reimplemented: two samplers that are meant to agree and are written twice
# will eventually disagree, and the symptom would be rows extracted that were never
# filtered.
from relevance import richest  # noqa: E402

STAGE = "extract"

SUMMARY_FIELDS = ["pain", "desire", "belief", "tried", "objection",
                  "misconception", "trigger_moment", "info_source"]
VERBATIM_FIELDS = ["emotional_phrase", "phrasing", "verbatim"]
ALL_FIELDS = SUMMARY_FIELDS + VERBATIM_FIELDS


def to_text(r):
    """Same rule as relevance.to_text: the subreddit is withheld on purpose.

    Extraction does not label the speaker, so the leak is less damaging here -- but it
    still steers the pain/desire/belief wording toward whatever the subreddit is about,
    and the fix costs nothing. See relevance.to_text for the measurement.
    """
    return f"[{r['comment_id']}] {r['body'][:1500]}"


def read_corpus():
    """Prefer the LLM-filtered corpus; fall back to the regex-filtered one."""
    for name in ("relevant2.csv", "relevant.csv"):
        p = C.out_dir() / name
        if p.exists():
            with open(p, encoding="utf-8-sig") as f:
                rows = [r for r in csv.DictReader(f) if r.get("body")]
            if rows:
                print(f"corpus: {name} ({len(rows)} rows)")
                if name == "relevant.csv":
                    print("  NOTE: layer 2 has not run, so this corpus still contains")
                    print("        known false positives. Run relevance.py first.")
                return rows
    return None


def loose(s):
    """Normalise for substring comparison without allowing a rewrite through.

    Collapses whitespace and case only. Deliberately does NOT strip punctuation: if a
    model changes "he's" to "he is" that IS a rewrite and should fail the check.
    """
    return re.sub(r"\s+", " ", (s or "")).strip().lower()


def verify_row(src_body, row, recased=None):
    """Blank any verbatim field not in the source; re-case any that differ only by case.

    Returns the blanked field names; appends re-cased ones to `recased` if given.
    """
    hay = loose(src_body)
    problems = []
    if recased is None:
        recased = []
    strict = C.norm(src_body)
    for f in VERBATIM_FIELDS:
        val = (row.get(f) or "").strip()
        if not val:
            continue
        if loose(val) not in hay:
            row[f] = ""
            problems.append(f)
        elif C.norm(val) not in strict:
            # Matches only when case is ignored: the model re-capitalised the fragment,
            # usually sentence-initially. Two bad options and one good one.
            #
            # Blanking it throws away real material over a cosmetic difference. Keeping
            # it as-is makes the deliverable's central promise false -- README says every
            # quote is an exact copy of text in the comment, and a reader who clicks the
            # permalink is looking at the actual words. verify.py agrees with the README
            # and not with this function, so the same quote passed here and failed there:
            # a <market> test run scored 22/23 on a quote extract.py had accepted.
            #
            # So: RECOVER the source's own casing instead. The quote stays, the claim
            # stays true, and the two checks stop disagreeing.
            #
            # Found by case-insensitive SEARCH rather than by index arithmetic: loose()
            # and C.norm() do different things (loose lowercases; norm unescapes HTML and
            # straightens quotes), so an offset in one does not reliably address the
            # other. Searching returns the source's own text whatever the lengths differ by.
            m = re.search(re.escape(" ".join(val.split())), strict, re.I)
            if m:
                row[f] = m.group(0)
                recased.append(f)
            else:
                row[f] = ""
                problems.append(f)
    return problems


def main():
    args = sys.argv[1:]
    market = C.market_arg(args, "extract.py")
    C.load_market(market)

    rows = read_corpus()
    if not rows:
        print(f"no corpus. run:  {C.PY} scripts/report.py {market}")
        sys.exit(1)

    # Extraction had NO sampling at all, in the CLI or the UI -- it processed whatever
    # survived the filter. On a full corpus that is ~5,200 rows and 24 pastes, on top of
    # relevance's 26, against a stated 12-paste-per-stage target. Same flag, same
    # sampler, same manifest as relevance.
    top = 0
    for a in args:
        if a.startswith("--top="):
            top = int(a.split("=")[1])
    if "--collect" in args:
        remembered = C.run_params("extract").get("top", 0)
        if top and remembered and top != remembered:
            print(f"--top={top} does not match the batches (--top={remembered}).")
            sys.exit(1)
        if not top and remembered:
            top = remembered
            print(f"--top={top} recovered from run-manifest.json\n")
    if top:
        before = len(rows)
        rows = richest(rows, top, prefer_llm=True)
        print(f"--top={top}: extracting {len(rows):,} of {before:,} filtered comments,")
        print("  chosen by length and balanced across speaker types (not random)\n")

    template = C.prompt_for("extract").read_text(encoding="utf-8")
    # A QUARTER of the relevance budget. Relevance returns 2 fields per row; extraction
    # returns 11, so its reply is roughly five times larger for the same input. At the
    # full budget a batch needed ~29k output tokens against a 32k cap, and a reply
    # truncated mid-array is unparseable -- losing the ENTIRE batch, not one row.
    #
    # Halving it once was not enough. At //2 the model returned 140 of 203 rows: 16 rows
    # for one 69-row batch. That is the same truncation failure in its partial, silent
    # form -- the reply stops early but still parses, so nothing errors and 28% of the
    # corpus quietly vanishes. Halved again, trading two or three extra pastes for rows
    # that actually come back.
    batches = llm.batch_rows(rows, to_text, budget=llm.BATCH_CHARS // 4)
    writing = not ("--collect" in args or "--api" in args or "--force" in args)
    llm.report_batches(STAGE, batches, rows, writing=writing, market=market)

    if "--collect" in args:
        results = llm.read_paste_replies(STAGE)
        if not results:
            print("No replies found in prompts/batches/replies/.")
            sys.exit(1)
    elif "--api" in args:
        results = []
        for i, batch in enumerate(batches, 1):
            body = "\n".join(to_text(r) for r in batch)
            prompt = (template.replace("{{BATCH}}", body)
                      .replace("{{N}}", str(i)).replace("{{TOTAL}}", str(len(batches))))
            print(f"  batch {i}/{len(batches)} ({len(batch)} rows)")
            got = llm.parse_json_rows(llm.call_api(prompt, max_tokens=32000))
            if not got:
                print("    returned nothing usable")
            results.extend(got)
    else:
        d, paths = llm.write_paste_batches(STAGE, template, batches, to_text)
        C.record_run("extract", top=top, rows_in=len(rows), batches=len(paths),
                     prompt=C.prompt_for("extract").name)
        print(f"\nwrote {len(paths)} batch files to {d}")
        print(f"read {d / (STAGE + '-HOW-TO.txt')}")
        print(f"then: {C.PY} scripts/extract.py {market} --collect")
        return

    by_id = {r["comment_id"]: r for r in rows}
    out_rows, bad_id, blanked = [], 0, collections.Counter()
    seen = set()
    dup_id, empty_row = 0, []
    recased = collections.Counter()

    for res in results:
        cid = str(res.get("id", "")).strip()
        src = by_id.get(cid)
        if not src:
            bad_id += 1
            continue
        if cid in seen:
            dup_id += 1
            continue
        seen.add(cid)

        row = {f: (res.get(f) or "").strip() for f in ALL_FIELDS}
        rec = []
        for f in verify_row(src["body"], row, rec):
            blanked[f] += 1
        for f in rec:
            recased[f] += 1
        if not any(row.values()):
            # Every field empty. Either the model returned nothing usable, or
            # verify_row() blanked all three quotes for not appearing in the source.
            #
            # This row is DROPPED, and `seen` already contains its id -- so it is not in
            # `missing` and the shortfall check below passes while extracted.csv is
            # short by one. A comment whose every quote was invented therefore vanishes
            # with nothing said, which is the precise failure this file exists to
            # prevent. Zero on the shipped run; unbounded by construction.
            empty_row.append(cid)
            continue
        row.update({
            "comment_id": cid,
            "subreddit": src["subreddit"],
            "date": src.get("date", ""),
            "speaker": src.get("speaker_llm") or src.get("speaker", ""),
            "tier": src.get("tier", ""),
            "permalink": src["permalink"],
        })
        out_rows.append(row)

    if not out_rows:
        print("\nNothing extracted. Nothing written.")
        sys.exit(1)


    # Rows dropped after seen.add() are counted as missing too, because from the
    # caller's point of view they were asked about and did not arrive.
    missing = [c for c in by_id if c not in seen] + empty_row
    print("\n" + "=" * 60)
    print(f"corpus in       {len(rows)}")
    print(f"extracted       {len(out_rows)}")
    if bad_id:
        print(f"unknown ids     {bad_id}  <- ids not present in the batch")
    if dup_id:
        print(f"duplicate ids   {dup_id}  <- model returned the same id twice; "
              f"first kept")
    if empty_row:
        print(f"EMPTY ROWS      {len(empty_row)}  <- every field blank or blanked by "
              f"the verbatim check")
        print(f"                {', '.join(empty_row[:6])}"
              + (" ..." if len(empty_row) > 6 else ""))
    if missing:
        print(f"no result for   {len(missing)}  <- re-run those batches")
    print("\nfield fill rates:")
    for f in ALL_FIELDS:
        n = sum(1 for r in out_rows if r.get(f))
        print(f"   {f:<18} {n:>5}  {n/len(out_rows):>4.0%}")
    if blanked:
        # The number that matters most. A high count here means the model is inventing
        # quotes, and the avatars built from it must not be trusted until it is fixed.
        total = sum(blanked.values())
        print(f"\nVERBATIM CHECK: {total} quote(s) blanked for not appearing in source")
        for f, n in blanked.most_common():
            print(f"   {f:<18} {n}")
        if total > len(out_rows) * 0.15:
            print("   ^ that is a high rate. Tighten the prompt and re-run before")
            print("     building avatars; do not ship quotes from this batch.")
    else:
        print("\nVERBATIM CHECK: every quote found in its source comment.")
    if recased:
        n_rec = sum(recased.values())
        print(f"  {n_rec} quote(s) RE-CASED to match the source exactly -- the model")
        print("  changed capitalisation. Kept, with the source's own casing restored,")
        print("  so the quote is still an exact copy of text in the comment.")
        for f, n in recased.most_common():
            print(f"   {f:<18} {n}")
    print("=" * 60)

    C.record_run("extract-collect", top=top, rows_in=len(rows),
                 extracted=len(out_rows), no_result=len(missing), unknown_ids=bad_id,
                 verbatim_blanked=sum(blanked.values()),
                 duplicate_ids=dup_id, empty_rows=len(empty_row),
                 verbatim_recased=sum(recased.values()))

    # A shortfall now STOPS the pipeline. This check already existed and already printed
    # the right words -- and the warning was walked past, then written into the
    # deliverable as a deliberate "cap on clinical rows", which it never was. 203 rows
    # were sent, the model returned 140, and 0 were lost downstream: the model simply
    # omitted 28% of what it was asked about. A stage that returns 72% of its rows is not
    # a stage that succeeded, so it exits non-zero and run.py halts on it.
    if missing:
        ids = ", ".join(missing[:6]) + (" ..." if len(missing) > 6 else "")
        held = llm.locate(missing, batches, "extract")
        print("\n" + "!" * 60)
        print(f"INCOMPLETE: {len(missing)} of {len(rows)} rows came back with no result.")
        print(f"  {ids}")
        if held:
            print("\nThey are in:  " + ",  ".join(held))
        print("\nThe model omitted them; nothing was lost downstream. Re-run the batches")
        print("that contain them and collect again — already-answered batches are")
        print("re-read from disk, so nothing is repeated:")
        print(f"    {C.PY} scripts/extract.py {market} --collect")
        print("\nBuilding avatars now would silently under-represent whichever speaker")
        print("type those rows belong to.")
        print("!" * 60)
        sys.exit(1)

    # Written only after the shortfall check above, matching relevance.py. Writing
    # first and exiting second leaves an extracted.csv short by however many rows the
    # model skipped or the verbatim check emptied -- and a short extract is
    # indistinguishable from a small one to everything downstream.
    fields = (["comment_id", "subreddit", "date", "speaker", "tier"]
              + ALL_FIELDS + ["permalink"])
    out = C.out_dir() / "extracted.csv"
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(out_rows)
    print(f"wrote {out.name}")

    print(f"NEXT:  {C.PY} scripts/avatars.py {market}")


if __name__ == "__main__":
    main()
