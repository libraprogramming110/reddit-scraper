"""Contract test for a market's filter. Run before any sweep.

    py scripts/selftest.py <market>
    py scripts/selftest.py <market>

The cases live in the market config under `selftest_cases`, not in this file, because
the traps are market-specific: "at the height of" is the idiom that breaks the height
market, "splitting hairs" is the one that breaks the hair market. A new market supplies
its own.

Every case is a real defect class found while building, not an invented example. If one
regresses, the corpus silently gets smaller or dirtier rather than erroring — which is
exactly the failure this pipeline exists to avoid.

The shapes worth copying into any new market:
  - a curly apostrophe        (fails every pattern written with a straight quote)
  - an HTML entity            (live archive bodies carry &gt;)
  - an idiom that looks right (matches the topic word, means something else)
  - speaker precedence        (a professional must not read as a sufferer/parent)
  - a relation named in speaker.* but missing from relevance.person (silently
    unreachable class — this one shipped once and matched nothing)
"""

import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C  # noqa: E402


def llm_contract(market, conf):
    """Layer 2 checks that need no API call.

    The LLM layer had NO tests at all, while producing the `speaker` label that
    avatars.py partitions on. That is how the worst defect in this build survived to a
    finished deliverable: 26 comments labelled `clinician`, every one of them from a
    clinical subreddit, not one containing a professional declaration. The model was
    reading `r/endocrinology:` off the front of the prompt.

    What can be tested without spending a token is the MACHINERY around the model: what
    it is shown, which labels are accepted, and what happens to a label the text does not
    support. The model's judgement itself is not tested here -- that needs a live call,
    and pretending otherwise would be the same false comfort as the missing tests were.
    """
    import relevance as R
    import extract as E

    checks = []

    # 1. Neither prompt may name the subreddit. This is the actual P0 regression.
    probe = {"comment_id": "abc123", "subreddit": "endocrinology",
             "body": "I do not know my exact bone age"}
    for name, fn in (("relevance", R.to_text), ("extract", E.to_text)):
        checks.append((
            name + ".to_text withholds the subreddit",
            "endocrinology" not in fn(probe),
            "26 patients were labelled clinician on the strength of r/endocrinology alone"))

    # 2. Every speaker class the config defines must be accepted by the collector.
    #    A class the config can produce but the collector rejects is silently unreachable
    #    -- the same shape as the `cousin` bug, one layer up.
    for cls in conf["speaker"]:
        checks.append((
            "collector accepts speaker class '" + cls + "'",
            cls in R.valid_speakers(),
            "a class the config defines but the collector drops can never appear"))

    # 3. The prompt must still carry the rule. Prompts are edited by hand and a deleted
    #    paragraph raises nothing.
    prompt = C.prompt_for("relevance").read_text(encoding="utf-8")
    checks.append((
        "relevance prompt forbids inferring the speaker from the subreddit",
        "JUDGE THE SPEAKER FROM WHAT THE PERSON SAYS" in prompt,
        "without it the model infers a profession from the setting"))

    # 4. Each prompt must have been WRITTEN for this market. Both were height-specific
    #    and shared by every market: <market> would have asked a hair-loss corpus
    #    whether it was about a child's height and rejected all of it, with no error.
    for stage in ("relevance", "extract"):
        path = C.prompt_for(stage)
        owner = C.prompt_market(path)
        checks.append((
            stage + " prompt was written for this market (" + path.name + ")",
            owner == market,
            "declares '" + str(owner) + "' -- a prompt for another market silently "
            "rejects this one's entire corpus"))

    # 5. The corroboration guard: an uncorroborated clinician must be demoted, and a
    #    genuine declaration must survive it.
    for body, claimed, expect, why in conf["llm_speaker_cases"]:
        got = claimed
        if claimed == "clinician" and not R.corroborated_clinician(
                {"body": body, "subreddit": ""}):
            got = "other"
        checks.append(("guard: " + body[:44], got == expect, why))

    print("\nLAYER 2 -- contract around the model (no API call)\n")
    failed = 0
    for label, ok, why in checks:
        failed += not ok
        print("  " + ("PASS" if ok else "FAIL") + "  " + label)
        if not ok:
            print("        this check exists because: " + why)
    return failed, len(checks)


def main():
    market = C.market_arg(sys.argv[1:], "selftest.py")
    conf = C.load_market(market)
    cases = conf.get("selftest_cases")
    if not cases:
        print(f"'{market}' has no selftest_cases in its config.")
        print("Add them before running a sweep — an untested filter fails quietly.")
        sys.exit(1)

    # Layer 2 cases were optional (`conf.get(..., [])`), so a market that omitted them
    # got a green run with the clinician-corroboration guard COMPLETELY untested -- the
    # guard that exists to stop patients being labelled doctors. Layer 1 cases have
    # always been mandatory; these now behave the same way.
    if not conf.get("llm_speaker_cases"):
        print(f"'{market}' has no llm_speaker_cases in its config.")
        print("Every market needs at least two: one patient who SOUNDS clinical (bone")
        print("age, IGF-1, percentiles) and one genuine professional declaration.")
        print("Without them the clinician guard is untested in both directions, and")
        print("that guard is the only thing standing between a real quote and an")
        print("invented person.")
        sys.exit(1)

    # A speaker class with no case is silently unreachable, and this has already shipped
    # once: `cousin` appeared in speaker.other_observer but not in relevance.person, so
    # layer 1 filtered those rows out before the speaker check ever ran and the class
    # matched zero rows forever.
    #
    # NOTE, tested and rejected: parsing relation words out of the speaker regexes and
    # checking them against `person` does NOT work. It yields `bas`, `bmy`, `ediatrician`
    # (from `pa?ediatrician`), and cannot tell a relation (cousin) from a profession
    # (dietitian) or a verb (losing). It fails valid configs. Coverage does work -- delete
    # `cousin` from relevance.person and the other_observer case flips to relevant=False,
    # so the suite goes red for the right reason.
    covered = {c[3] for c in cases if c[3]}
    uncovered = [k for k in conf["speaker"] if k not in covered]
    if uncovered:
        print(f"'{market}' has speaker classes with no selftest_case: "
              f"{', '.join(uncovered)}")
        print("Add one case per class. A class the config defines but no case exercises")
        print("can be filtered out by relevance.person before the speaker check ever")
        print("runs, and then it matches nothing forever without erroring.")
        sys.exit(1)

    print(f"market: {market}  ({len(cases)} cases)\n")
    failed = 0
    for body, sub, want_rel, want_cls, why in cases:
        item = {"body": body, "subreddit": sub}
        rel = C.is_relevant(item)
        cls = C.classify(item) if rel else None
        ok = rel == want_rel and (want_cls is None or cls == want_cls)
        failed += not ok
        print(f"  {'PASS' if ok else 'FAIL'}  relevant={str(rel):<5} "
              f"class={str(cls):<16} {body[:42]}")
        if not ok:
            print(f"        expected relevant={want_rel} class={want_cls}")
            print(f"        this case exists because: {why}")

    f2, n2 = llm_contract(market, conf)
    failed += f2
    total = len(cases) + n2

    print()
    if failed:
        print(f"{failed} of {total} FAILED — do not sweep until this is green")
        sys.exit(1)
    print(f"all {total} passed")


if __name__ == "__main__":
    main()
