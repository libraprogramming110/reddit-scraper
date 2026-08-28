"""Stage 1 -- build the subreddit map, then find the threads. Arctic Shift only.

    py scripts/discover.py <market> --map    # 1. propose subreddits -> subs.txt
    (a human edits subs.txt)                 # 2. THE CURATION GATE
    py scripts/discover.py <market>          # 3. find threads -> discovery.json

WHY THERE IS A HUMAN GATE IN THE MIDDLE
Arctic Shift can only find subreddits whose NAME matches a prefix. Verified 2026-08-23:
searching "short" returns r/short and r/shortguys, but also r/Shortsqueeze (stock trading)
and r/shorthairchicks. And it CANNOT find r/ScienceBasedParenting or r/AskDocs from the word
"height" at all, even though both host the discussion we want.

No regex reliably separates those. A human glance costs a minute and prevents a poisoned
corpus, so the map is proposed automatically and approved manually. The curated section of
subs.txt is where domain knowledge enters the system, and the README says so plainly rather
than implying the tool is exhaustive.

PullPush is not used. Its 429 body states it does not provide free scraping resources for
agents and directs commercial users to a paid service.
"""

import collections
import csv
import datetime as dt
import re
import sys
from pathlib import Path

# Subreddit descriptions contain emoji, and the default Windows console is cp1252, which
# raises UnicodeEncodeError on the first one and kills the run. Hit for real on r/TallGirls
# ("🌟 Welcome to TallGirls"). the client's machine and console encoding are unknown, so this
# is not optional.
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C  # noqa: E402

AS = "https://arctic-shift.photon-reddit.com/api/{path}/search?{qs}"
PAGE = 100

# Name search turns up a long tail of dead subreddits -- "HeightGainBooks" and
# "HeightGrowthJourney" both have 1 subscriber. Below this they cost a request and
# return nothing, so they never reach the human.
MIN_SUBSCRIBERS = 200

# How many of each low-confidence tier to print into subs.txt. The rest are
# named in candidates.csv, never merely counted. 40 is what fits before the
# file stops being something a person will actually read -- the original
# reason scoring exists at all.
SHOW_PER_TIER = 40

# The archive's maximum for one subreddits/search call; 2000 returns HTTP 400.
# This was 100, which is not an API limit -- it is simply what the code asked
# for, and 9 of the hair-loss market's 15 prefixes hit it with nothing printed to say so.
# r/BlackWomenDivest, a subreddit the market ALREADY USES, sat past the cutoff
# and was reported as "not returned by any prefix". Results arrive roughly
# largest-first, so a truncated page loses the tail, not the headline subs.
NAME_SEARCH_LIMIT = 1000

SECTIONS = ("wholesale", "keyword", "rejected")


# Subreddits whose sweep stopped because it ran out of allowed pages rather than out of
# posts. page_through() appends to this; find_threads() reports and clears it. Module
# state is not lovely, but the alternative is threading a return value through every call
# site, and the thing being reported is exactly the sort of fact that gets dropped when
# it is inconvenient to plumb.
_TRUNCATED = []


def page_through(path, base_params, cap_pages=10, max_422=4, max_retries=7, label=None):
    """Page forward through Arctic Shift using created_utc as the cursor.

    WHY THE CEILING IS DANGEROUS HERE AND NOT ELSEWHERE

    This walks FORWARD from conf["since"] with sort="asc", so the pages arrive
    oldest-first. Every way this loop can stop therefore truncates the RECENT end. Run
    out of pages on a busy subreddit and you do not get a thinner spread across the whole
    window -- you get 2021 and nothing after it.

    Measured 2026-08-28 on the SHIPPED <market> corpus: r/short, the flagship subreddit
    for that market, ends on 2021-04-13. Not because it went quiet -- it has posts
    through 2026 -- but because 20 pages x 100 rows is 2,000 posts and it hit that
    exactly. Every one of those 20 pages came back full with 100 new rows. Six other
    subreddits stopped the same way, and together they are 41% of the corpus.

    Nothing said so. The function returned its dict and the caller could not tell a
    subreddit that ran out from one that was cut off, which is the same failure as
    name_search's silent 100-row cap -- except that one lost the smallest subreddits and
    this one loses the present.

    So: stopping on the cap is now recorded and reported. The other two stop conditions
    are genuine end-of-data and stay quiet.
    """
    got, cursor, pages = {}, base_params.get("after"), 0
    newest_seen = None
    while pages < cap_pages:
        params = dict(base_params, limit=PAGE, sort="asc")
        if cursor:
            params["after"] = cursor
        data = C.fetch(AS.format(path=path, qs=C.q(params)), "arctic",
                       max_422=max_422, max_retries=max_retries)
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
        if newest and (newest_seen is None or newest > newest_seen):
            newest_seen = newest
        if new == 0 or newest is None or len(data) < PAGE:
            return got
        cursor = newest + 1

    # Fell out of the while: every page was full and the cap stopped us, so there is
    # more data after `newest_seen` that was never requested.
    if label:
        _TRUNCATED.append((label, newest_seen, len(got)))
    return got


def report_truncation(conf):
    """Name every sweep that hit its page ceiling, and say what it cost."""
    if not _TRUNCATED:
        return 0
    print(f"\n  {'!' * 62}")
    print(f"  {len(_TRUNCATED)} sweep(s) stopped at the page limit, NOT at the end of the")
    print("  data. Posts are read oldest-first, so what is missing is the MOST RECENT")
    print("  material -- these subreddits are frozen at the date shown:\n")
    for label, newest, n in sorted(_TRUNCATED, key=lambda x: x[1] or 0):
        when = (dt.datetime.fromtimestamp(newest, dt.timezone.utc).strftime("%Y-%m-%d")
                if newest else "unknown")
        print(f"     {label:<34} {n:>5} posts, stops {when}")
    print(f"\n  The window you asked for runs from {conf['since']} to now. Anything above")
    print("  that stops years short is a page-limit artefact, not a quiet subreddit.")
    print("  Raise max_pages in the market config and re-run -- the archive responses")
    print("  already fetched are cached, so only the missing pages cost anything.")
    print(f"  {'!' * 62}")
    n = len(_TRUNCATED)
    _TRUNCATED.clear()
    return n


# --- stage 1a: propose the map -------------------------------------------------
def name_search(prefixes):
    """Find subreddits whose name starts with each prefix."""
    found, truncated, harmless = {}, [], []
    for pref in prefixes:
        url = AS.format(path="subreddits", qs=C.q(
            {"subreddit_prefix": pref, "limit": NAME_SEARCH_LIMIT}))
        data = C.fetch(url, "arctic") or []
        kept = 0
        for s in data:
            name = s.get("display_name")
            if not name or name in found:
                continue
            subs = s.get("subscribers") or 0
            if subs < MIN_SUBSCRIBERS or s.get("over18"):
                continue
            found[name] = {
                "name": name,
                "subscribers": subs,
                "desc": C.norm((s.get("public_description") or "") + " "
                               + (s.get("title") or "")),
            }
            kept += 1
        # A truncated page only MATTERS if the cut happened above the subscriber gate.
        #
        # The archive returns subreddits largest-first (verified 2026-08-28 across three
        # prefixes: every response is sorted by subscribers descending). So if the last
        # row of a full page is already below MIN_SUBSCRIBERS, everything past the
        # ceiling is smaller still and would have been dropped anyway -- the truncation
        # cost nothing. If the last row is still ABOVE the gate, eligible subreddits are
        # genuinely missing and the operator has to do something about it.
        #
        # Measured on the hair-loss market's first full-limit run: hair, black and thin all filled
        # the 1000-row ceiling, and their smallest returned rows were 1, 191 and 1
        # subscribers against a gate of 200. All three cuts were harmless. Reporting
        # them identically to a real loss would be three false alarms in one run, which
        # is how a warning stops being read -- the same reason the keyword sweep's "+0"
        # had to be split into "returned nothing" and "already collected".
        smallest = min((s.get("subscribers") or 0 for s in data), default=0)
        capped = len(data) >= NAME_SEARCH_LIMIT
        lost_eligible = capped and smallest >= MIN_SUBSCRIBERS
        note = ""
        if lost_eligible:
            note = f"   <- HIT THE LIMIT at {smallest:,} subs; ELIGIBLE SUBS MISSING"
        elif capped:
            note = "   <- hit the limit, but below the gate already; nothing lost"
        print(f"   {pref:<10} {len(data):>5} returned, {kept:>3} above "
              f"{MIN_SUBSCRIBERS} subscribers" + note)
        if lost_eligible:
            truncated.append(f"{pref} (cut at {smallest:,} subs)")
        elif capped:
            harmless.append(pref)

    if truncated:
        print(f"\n   {len(truncated)} prefix(es) filled the {NAME_SEARCH_LIMIT}-row ceiling")
        print(f"   while still ABOVE the {MIN_SUBSCRIBERS}-subscriber gate, so real")
        print("   candidates are missing from this list:")
        for t in truncated:
            print(f"     {t}")
        print("   Narrow the prefix (a longer prefix returns fewer), or split it into")
        print("   two more specific ones, and run --map again.")
    if harmless:
        print(f"\n   {len(harmless)} prefix(es) filled the ceiling but had already")
        print(f"   descended below {MIN_SUBSCRIBERS} subscribers: {', '.join(harmless)}")
        print("   Nothing eligible was lost -- results are returned largest-first.")
    return found


def score_candidates(candidates):
    """Rank every candidate and SUGGEST a tier. Nothing is discarded here.

    Sorting by subscribers was tried first and produced an unusable list: of 342
    candidates, the top by size were r/shortscarystories (848k), r/shortcuts (Apple
    automation, 446k) and r/Shortsqueeze (stock trading, 279k), while r/growingtaller
    (1.4k) sat near the bottom. Nobody reads 342 lines to find 12, so the gate would
    have been rubber-stamped -- which is worse than having no gate at all. Description
    scoring is what makes the list readable, and that part was right.

    WHAT WAS WRONG, MEASURED 2026-08-27 AGAINST THE 21 SUBREDDITS THE HAIR-LOSS MARKET ALREADY USES

    The old version REJECTED anything failing `core`, and it rejected 7 of those 21 --
    a third of a list a human had curated by reading them. Two separate faults:

    1. `core` was asking the wrong question. It tests whether a subreddit is ABOUT the
       problem, so r/HaircareScience, r/curlyhair, r/BlackHair and r/Hair were dropped
       for describing hair CARE rather than hair LOSS. But this pipeline already has a
       word for a broad subreddit that merely HOSTS the discussion: [keyword]. The
       wholesale test was being used to decide keyword eligibility, which is why
       curated_subs has to be hand-written -- discovery could not propose its members.

    2. `junk` cannot read idiom. r/Naturalhair describes itself as "All about going
       natural, hair porn and other stuff too!" and was killed by the token `porn`.
       In that community the phrase means attractive-hair photos.

    So: no candidate is dropped. Each gets a tier and a reason, both visible.

        wholesale  core AND body   -> the subreddit is about this market
        keyword    body, no core   -> hosts the discussion, search it by term
        weak       neither         -> probably unrelated, ranked last but SHOWN
        junk       junk hit        -> shown with the token that fired, so idiom
                                      failures like "hair porn" are correctable
        nodesc     no description  -> cannot be judged from text; size decides

    A caller that wants the old behaviour filters on tier. Nothing here decides for
    them, because 324 candidates vanishing behind a count is the same silent-discard
    shape that produced 63 lost rows and 26 fake clinicians.
    """
    sc = C.cfg()["candidate_scoring"]
    core = re.compile(sc["core"], re.I)
    body = re.compile(sc["body"], re.I)
    junk = re.compile(sc["junk"], re.I)

    ORDER = {"wholesale": 0, "keyword": 1, "nodesc": 2, "weak": 3, "junk": 4}

    # Within a tier, rank by HOW MANY DISTINCT market words the description uses, not
    # by how big the subreddit is. Size alone put r/BlackPeopleTwitter (5.9M) and
    # r/blackcats (696k) at the top of the hair-loss market's keyword suggestions, because `body`
    # scores the single token "black" -- which for that market is a real signal in
    # combination and noise on its own. Counting distinct hits separates them without
    # any new config: r/Natural_Hair matches five, r/blackcats matches one.
    toks = [re.compile(x, re.I) for x in sc["body"].split("|") if x.strip()]

    def signal(text):
        return sum(1 for pat in toks if pat.search(text)) if text else 0

    ranked, tally = [], collections.Counter()
    for v in candidates.values():
        d = v["desc"]
        hit = junk.search(d) if d else None
        if not d:
            tier, why = "nodesc", "no description to judge"
        elif hit:
            tier, why = "junk", f"matched junk: {hit.group(0)!r}"
        elif core.search(d) and body.search(d):
            tier, why = "wholesale", "describes this market directly"
        elif body.search(d):
            tier, why = "keyword", "adjacent - may host the discussion"
        else:
            tier, why = "weak", "description does not match this market"
        ranked.append(dict(v, tier=tier, why=why, signal=signal(d)))
        tally[tier] += 1

    ranked.sort(key=lambda v: (ORDER[v["tier"]], -v["signal"], -v["subscribers"]))
    return ranked, tally


def write_candidates_csv(ranked):
    """Every candidate, with its tier and the reason -- nothing hidden behind a count.

    subs.txt stays readable by showing only the plausible tiers in full. This file is
    the audit trail: if the operator suspects something was wrongly demoted, it is here
    with the reason, and grep answers the question in one line.
    """
    path = C.out_dir() / "candidates.csv"
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["subreddit", "subscribers", "suggested_tier", "market_words",
                    "why", "description"])
        for v in ranked:
            w.writerow([v["name"], v["subscribers"], v["tier"], v["signal"],
                        v["why"], v["desc"]])
    return path


def write_subs_file(conf, ranked, tally):
    """Emit subs.txt: pre-approved sections, then SUGGESTED candidates by tier."""
    path = C.out_dir() / "subs.txt"
    known = {s.lower() for s in conf["seed_subs"]} | {
        s.lower() for s in conf["curated_subs"]}
    fresh = [v for v in ranked if v["name"].lower() not in known]

    def block(tier):
        return [v for v in fresh if v["tier"] == tier]

    def render(v):
        return f"# {v['name']:<28} {v['subscribers']:>9,} subs   {v['desc'][:80]}"

    lines = [
        "# Subreddit map for market: " + conf["market"],
        "# Edit this file, then re-run without --map.",
        "#",
        "# [wholesale] the whole subreddit is on-topic -> every post is pulled",
        "# [keyword]   broad subreddit -> only posts matching thread_terms are pulled",
        "# [rejected]  ignored (kept so the decision stays visible, not forgotten)",
        "#",
        "# To INCLUDE a candidate: move its line into [wholesale] or [keyword] and",
        "# delete the leading '#'. Lines starting with # are ignored.",
        "",
        "[wholesale]",
    ]
    lines += list(conf["seed_subs"])
    for v in block("wholesale"):
        lines.append(render(v) + "   <- SUGGESTED")
    lines += ["", "[keyword]"]
    lines += list(conf["curated_subs"])
    for v in block("keyword"):
        lines.append(render(v) + "   <- SUGGESTED")

    lines += ["", "[rejected]",
              "# Nothing below was discarded -- every candidate is listed, and all of",
              "# them are in candidates.csv with the reason. Suggestions are a starting",
              "# point, not a verdict: a subreddit does not have to be ABOUT this market",
              "# to be worth searching by keyword.",
              "#"]

    for tier, note in (("weak", "description does not match -- ranked last, still shown"),
                       ("junk", "matched a junk token; check the token, idiom fools it"),
                       ("nodesc", "no description; judge by name and size")):
        rows = block(tier)
        if not rows:
            continue
        lines.append(f"# --- {len(rows)} {tier}: {note}")
        for v in rows[:SHOW_PER_TIER]:
            suffix = f"   ({v['why']})" if tier == "junk" else ""
            lines.append(render(v) + suffix)
        if len(rows) > SHOW_PER_TIER:
            lines.append(f"#   ... and {len(rows) - SHOW_PER_TIER} more -- see candidates.csv")
        lines.append("#")

    lines += ["# Totals by suggested tier:"]
    for tier, n in tally.most_common():
        lines.append(f"#   {n:>4}  {tier}")

    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path, len(fresh)


def read_subs_file():
    """Parse subs.txt back into {section: [subreddit, ...]}."""
    path = C.out_dir() / "subs.txt"
    if not path.exists():
        return None
    out = {s: [] for s in SECTIONS}
    section = None
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = re.fullmatch(r"\[(\w+)\]", line)
        if m:
            section = m.group(1) if m.group(1) in out else None
            continue
        if section:
            out[section].append(line.split()[0])
    return out


# --- stage 1b: find the threads ------------------------------------------------
def report_config_drift(conf, subs):
    """Say where subs.txt and the market config disagree about which subs are in play.

    THE TWO-FILE PROBLEM

    seed_subs/curated_subs in markets/<name>.json are only ever read by --map. Once
    subs.txt exists, IT is what runs, and --map refuses to overwrite it (deliberately --
    it holds human curation). So editing the config does not change the next run, and
    the two files drift apart silently.

    Found 2026-08-27 removing r/Afrohair, a subreddit that does not exist in the archive
    at all. Deleting it from curated_subs looked like the fix and changed nothing: it
    was still in the saved subs.txt, so it would have stayed live in every subsequent
    run. Both files had to be edited, and nothing said so.

    This prints the disagreement rather than resolving it. Neither file is authoritative:
    subs.txt is more current on purpose (it holds ticks --map never saw), and the config
    is more current after an edit like the above. Only the operator knows which. Guessing
    would either discard curation or resurrect a dead subreddit.
    """
    in_cfg = {s.lower(): s for s in conf["seed_subs"] + conf["curated_subs"]}
    in_file = {s.lower(): s for s in subs["wholesale"] + subs["keyword"]}

    gone = [in_file[k] for k in in_file if k not in in_cfg]
    added = [in_cfg[k] for k in in_cfg if k not in in_file]
    if not gone and not added:
        return

    print("\n  NOTE: subs.txt and markets/" + conf["market"] + ".json disagree.")
    print("  subs.txt is what this run uses; the config is only read by --map.")
    if gone:
        print(f"    running but NOT in the config ({len(gone)}): {', '.join(gone)}")
        print("      -- a curation tick --map never saw, or something you deleted from")
        print("         the config and forgot to remove here.")
    if added:
        print(f"    in the config but NOT running ({len(added)}): {', '.join(added)}")
        print("      -- added to the config after subs.txt was saved. Add it to subs.txt")
        print("         by hand, or regenerate with --map --force (loses your ticks).")


def find_threads(conf, wholesale, keyword):
    """Posts from on-topic subs wholesale; posts matching thread_terms elsewhere."""
    posts = {}
    # How deep to page per subreddit. 20 pages x 100 rows = 2,000 posts, which was a
    # hardcoded default and turned out to be the binding constraint on the busiest
    # subreddits -- r/short hit it exactly and froze at 2021-04-13. How much history a
    # market has is a property of the market, not of the code, so it lives in the config.
    # The default keeps existing behaviour; what changed is that hitting it is reported.
    max_pages = int(conf.get("max_pages", 20))

    print(f"\nwholesale sweep -- {len(wholesale)} subreddits (every post)")
    dead = []
    for i, sub in enumerate(wholesale, 1):
        got = page_through("posts", {"subreddit": sub, "after": conf["since"]},
                           cap_pages=max_pages, label=f"r/{sub} (wholesale)")
        posts.update(got)
        # A wholesale sub returning nothing almost always means the NAME IS WRONG.
        # Found the hard way: r/heightgang and r/shortgirls were both written into the
        # config from assumption and neither exists. This line is what caught them, so
        # it is called out rather than left as a quiet "+0".
        if not got:
            dead.append(sub)
        print(f"   [{i}/{len(wholesale)}] r/{sub:<22} +{len(got)}"
              + ("   <- 0 posts; does this subreddit exist?" if not got else ""))
    if dead:
        print(f"\n  {len(dead)} wholesale subreddit(s) returned nothing: "
              f"{', '.join(dead)}")
        print("  Check the spelling. A sub that does not exist looks exactly like a")
        print("  sub with no posts, and both quietly shrink the corpus.")

    print(f"\nkeyword sweep -- {len(keyword)} subreddits x "
          f"{len(conf['thread_terms'])} terms")
    dead_kw, overlap_kw = [], []
    for i, sub in enumerate(keyword, 1):
        before = len(posts)
        # Count what the SUBREDDIT RETURNED, separately from what was new to the corpus.
        #
        # This used to report only `len(posts) - before`, i.e. net-new unique posts. A
        # keyword subreddit whose posts had already been pulled by the wholesale sweep
        # therefore printed "+0 <- nothing; check the name or the terms" while being
        # perfectly alive and on-topic. A live-but-overlapping sub and a misspelt one
        # produced identical output, so the warning could not be trusted -- and an
        # untrustworthy warning is worse than none, because it teaches you to skim past
        # the line that matters.
        returned = {}
        for term in conf["thread_terms"]:
            returned.update(page_through(
                "posts", {"subreddit": sub, "query": term, "after": conf["since"]},
                cap_pages=max(1, max_pages // 2),
                label=f"r/{sub} +{term} (keyword)"))
        posts.update(returned)
        new = len(posts) - before

        if not returned:
            dead_kw.append(sub)
            flag = "   <- returned NOTHING; check the name or the terms"
        elif not new:
            overlap_kw.append(sub)
            flag = "   <- all already collected wholesale (fine, not an error)"
        else:
            flag = ""
        print(f"   [{i}/{len(keyword)}] r/{sub:<22} {len(returned):>4} found, "
              f"+{new} new{flag}")

    # Summarised at the end, the same way the wholesale sweep does it. The per-line flag
    # scrolls past in a list of a dozen subreddits; the wholesale sweep learned that the
    # hard way with r/heightgang, and there was no reason for the keyword sweep to repeat
    # the lesson separately. A dead KEYWORD sub is in fact easier to miss: it is not in
    # seed_subs, so nothing else in the run ever mentions it again.
    if dead_kw:
        print(f"\n  {len(dead_kw)} keyword subreddit(s) returned nothing: "
              f"{', '.join(dead_kw)}")
        print("  Check the spelling. A sub that does not exist looks exactly like a")
        print("  sub where nobody discusses this, and both quietly shrink the corpus.")
    if overlap_kw:
        print(f"\n  {len(overlap_kw)} keyword subreddit(s) returned only posts already")
        print(f"  held from the wholesale sweep: {', '.join(overlap_kw)}")
        print("  Not a problem -- they are listed so a zero is never mistaken for a fault.")

    find_threads.truncated = report_truncation(conf)
    return posts


def main():
    args = sys.argv[1:]
    market = C.market_arg(args, "discover.py")
    conf = C.load_market(market)
    print(f"MARKET: {market} -- {conf['label']}")
    print(f"SOURCE: {conf['source']}\n")

    if "--map" in args:
        # subs.txt is the ONE file in this pipeline that holds human judgement, and it
        # lives in out/ next to regenerable data. Overwriting it would silently destroy
        # the curation and look like the tool working normally -- so refuse.
        existing = C.out_dir() / "subs.txt"
        if existing.exists() and "--force" not in args:
            print(f"{existing} already exists and may contain your curation.")
            print(f"  To keep it   : just run  {C.PY} scripts/discover.py " + market)
            print("  To regenerate: add --force  (YOUR EDITS WILL BE LOST)")
            sys.exit(1)

        # --force is not enough on its own when regenerating would LOSE something.
        #
        # write_subs_file() rebuilds the sections from seed_subs/curated_subs verbatim,
        # so any subreddit ticked into subs.txt by hand and never copied back into the
        # config disappears. Measured 2026-08-27 on the hair-loss market: four subreddits promoted
        # by hand on 2026-08-25 -- alopecia, ScalpPsoriasis, scalpcare, HairSystem --
        # were live in subs.txt and absent from the config. A --force regeneration would
        # have dropped all four with no error, and the operator had already been told to
        # press the button that does it.
        #
        # A printed warning is not a guard here. --force is usually run from a UI, where
        # the output is a scrolling pane nobody reads until something has already gone
        # wrong, and the loss is invisible afterwards: the new subs.txt looks exactly
        # like a correct one. So refuse, name what would go, and make the escape hatch
        # explicit rather than implied. --force means "I accept losing my edits";
        # --force-drop means "and I have read which subreddits those are".
        if existing.exists():
            current = read_subs_file() or {"wholesale": [], "keyword": []}
            in_cfg = {s.lower() for s in conf["seed_subs"] + conf["curated_subs"]}
            losing = [s for s in current["wholesale"] + current["keyword"]
                      if s.lower() not in in_cfg]
            if losing and "--force-drop" not in args:
                print(f"REFUSING: regenerating would drop {len(losing)} subreddit(s) that")
                print("are running now and are not in the market config:\n")
                for s in losing:
                    print(f"    r/{s}")
                print("\nThese were ticked into subs.txt by hand. Regenerating rebuilds the")
                print("sections from the config, so they would vanish and the corpus would")
                print("silently shrink.\n")
                print("  Keep them (recommended): add them to seed_subs / curated_subs in")
                print(f"     markets/{market}.json, then run this again. Both files then")
                print("     agree and the regeneration is safe.")
                print("  Drop them on purpose:   add --force-drop")
                sys.exit(1)
            if losing:
                print(f"--force-drop: discarding {len(losing)} hand-ticked subreddit(s): "
                      f"{', '.join(losing)}")

        print("STAGE 1a -- proposing the subreddit map (name search)")
        discovered = name_search(conf["subreddit_prefixes"])
        ranked, tally = score_candidates(discovered)
        csv_path = write_candidates_csv(ranked)
        path, n_extra = write_subs_file(conf, ranked, tally)
        print(f"\n{'=' * 64}")
        print(f"  {len(conf['seed_subs'])} pre-approved wholesale")
        print(f"  {len(conf['curated_subs'])} pre-approved keyword")
        print(f"  {len(discovered)} candidates found, {n_extra} new to this config")
        for tier, n in tally.most_common():
            print(f"      {n:>4} suggested {tier}")
        print(f"  every one of them is named in {csv_path.name} with its reason")
        print("=" * 64)
        print(f"\nNOW: open {path}")
        print("     move any useful candidate into [wholesale] or [keyword],")
        print("     delete its leading '#', then run:")
        print(f"\n     {C.PY} scripts/discover.py {market}")
        return

    subs = read_subs_file()
    if not subs:
        print(f"No subs.txt yet. Run:  {C.PY} scripts/discover.py {market} --map")
        sys.exit(1)

    wholesale, keyword = subs["wholesale"], subs["keyword"]
    if not wholesale and not keyword:
        print("subs.txt has no approved subreddits. Nothing to do.")
        sys.exit(1)
    print(f"subs.txt: {len(wholesale)} wholesale, {len(keyword)} keyword, "
          f"{len(subs['rejected'])} rejected")
    report_config_drift(conf, subs)

    posts = find_threads(conf, wholesale, keyword)
    truncated_count = getattr(find_threads, "truncated", 0)
    if not posts:
        print("\nNo posts found. Arctic Shift may be down, or subs.txt may be wrong.")
        sys.exit(1)

    # Gate before the expensive part: only pull comment trees for threads whose TITLE
    # already looks on-topic. Tree-pulling is ~1 request per thread and the measured
    # median thread has 3 comments, so run time scales with thread COUNT -- filtering
    # here is what keeps the sweep from taking all night for nothing.
    topic = C.cfg()["_rx"]["topic"]
    excl = C.cfg()["_rx"]["exclude"]
    threads, skipped = [], 0
    for p in posts.values():
        title = C.norm(p.get("title") or "")
        if topic.search(title) and not excl.search(title):
            threads.append(p["id"])
        else:
            skipped += 1

    by_sub = collections.Counter(p.get("subreddit") for p in posts.values())
    newest = max((C.ts_of(p) or 0) for p in posts.values())

    print("\n" + "=" * 64)
    print(f"DISCOVERY  |  {len(posts)} posts across {len(by_sub)} subreddits")
    print(f"           |  {len(threads)} threads with an on-topic title "
          f"({skipped} skipped)")
    print("=" * 64)
    print("\nTOP SUBREDDITS")
    for s, n in by_sub.most_common(25):
        print(f"   r/{s:<30} {n:>4}   [{C.tier_of(s)}]")
    print(f"\nNewest post: {dt.datetime.fromtimestamp(newest, dt.UTC):%Y-%m-%d}")

    # Compact thread index, sorted biggest-first. This is what fetch.py reads.
    # discovery.json holds every submission and reached 210 MB on this market; loading
    # that just to get a list of ids would put the whole set in RAM for nothing.
    import json as _json
    idx = []
    for tid in threads:
        p = posts.get(tid)
        if not p:
            continue
        idx.append({"id": tid, "subreddit": p.get("subreddit"),
                    "num_comments": p.get("num_comments") or 0,
                    "title": C.norm(p.get("title") or "")[:200],
                    "created_utc": C.ts_of(p)})
    idx.sort(key=lambda r: -r["num_comments"])
    with open(C.out_dir() / "threads.jsonl", "w", encoding="utf-8") as f:
        for r in idx:
            f.write(_json.dumps(r, ensure_ascii=False) + "\n")
    print(f"\nwrote threads.jsonl ({len(idx):,} threads, "
          f"{sum(r['num_comments'] for r in idx):,} comments expected)")

    # The whole scraping half of this pipeline recorded nothing. Everything the
    # manifest knew about was downstream of the corpus, and nothing described how the
    # corpus was built -- so the run was not reproducible at the stage that decides
    # what is IN it. max_pages matters most: it is the parameter that froze seven
    # subreddits in 2021, and a reader has to be able to see which value produced this.
    C.record_run("discover", max_pages=int(conf.get("max_pages", 20)),
                 wholesale_subs=len(wholesale), keyword_subs=len(keyword),
                 thread_terms=len(conf.get("thread_terms", [])),
                 posts_found=len(posts), threads_on_topic=len(idx),
                 comments_expected=sum(r["num_comments"] for r in idx),
                 truncated_sweeps=truncated_count,
                 since=conf.get("since"))

    C.save("discovery.json", {
        "market": market,
        "source": conf["source"],
        "wholesale_subs": wholesale,
        "keyword_subs": keyword,
        "thread_terms": conf["thread_terms"],
        "submissions": list(posts.values()),
        "subreddits": dict(by_sub),
        "thread_ids": sorted(threads),
        "threads_skipped_offtopic_title": skipped,
        "newest_post_utc": newest,
    })
    print(f"\nwrote {C.out_dir() / 'discovery.json'}")
    print(f"NEXT:  {C.PY} scripts/fetch.py {market}")


if __name__ == "__main__":
    main()
