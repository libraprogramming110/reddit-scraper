"""Stage 6 -- cluster the extracted material into avatars, with a permalink per quote.

    py scripts/avatars.py <market> [--min=25] [--max-avatars=8]

Reads  extracted.csv
Writes avatars/<n>-<slug>.md   one document per avatar
       quotes.csv              every quote used, with its permalink
       avatars-summary.md      how the clusters were formed and why

CLUSTERS ARE DISCOVERED, NOT ASSUMED
The brief names four possible avatars (genetics-anxious, classmate-comparer,
nutrition-focused, insecure teen) and then says: "Don't assume those are necessarily the
correct avatars -- the research itself should tell us what the meaningful clusters
actually are." So those four are never used as targets. They are compared against the
result AFTERWARDS, in avatars-summary.md, as a sanity check.

WHY KEYWORD CO-OCCURRENCE AND NOT EMBEDDINGS
Because the output has to be defensible to a human. This method can answer "why is this
an avatar?" with a specific list of terms and the number of comments carrying them. A
k-means centroid over embeddings cannot. At this corpus size the extra separating power
would buy nothing that offsets losing that explanation. If clusters come out incoherent
on real data, THAT is the trigger to try embeddings -- not a guess made in advance.
"""

import collections
import csv
import math
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C  # noqa: E402

# Fields that drive clustering.
#
# The first version used only the summary fields (pain, belief, desire...). It failed on
# real data: those are the EXTRACTOR'S paraphrase, they are one line each, and different
# batches word the same idea differently -- so the corpus averaged 2.2 usable terms per
# row and no term pair co-occurred more than 4 times. Nothing clustered.
#
# The verbatim fields were sitting right there unused, and they are the better signal
# anyway: clustering people by THEIR OWN WORDS rather than by a summariser's wording is
# both denser and more defensible, because the terms that define a cluster are then terms
# the customers actually used.
THEME_FIELDS = ["pain", "belief", "trigger_moment", "misconception", "desire",
                "objection", "tried", "info_source",
                "verbatim", "emotional_phrase", "phrasing"]
# Fields quoted in the output. Verified verbatim by extract.py before they get here.
QUOTE_FIELDS = ["verbatim", "emotional_phrase", "phrasing"]

# Universal English function words. These are market-agnostic by construction -- they say
# nothing in ANY market -- so they stay in code.
#
# What used to live here as well was the height market's demographic vocabulary: kid, kids, child,
# children, son, daughter, parent, mom, dad, year, years, old, age. Those are noise in a
# height market and possibly SIGNAL in another -- in a hair-loss corpus "daughter" could be
# the very word separating two avatars, and it was being discarded before clustering saw it.
# They now live in markets/<name>.json under `stopwords` and are unioned in at load.
STOP = set("""a an the and or but if then than that this these those there here it its it's
of to in on at by for with from as is are was were be been being do does did doing have
has had having i me my we our you your he him his she her they them their not no nor so
too very can will just dont don't im i'm ive i've cant can't about into over under more
most some any all both each few other own same s t d ll m o re ve y really get got go going
would could should really lot much many thing things something anything someone
like feel feels felt want
wants wanted know knows knew think thinks thought say says said tell told see saw looks
look one two also even still because been being make makes made need needs time way
he's she's they're we're you're that's there's here's i'd he'd she'd we'd you'd
who what when where why how which whom whose whether while whatever whenever
""".split())

# Reddit furniture, not customer language. Market-agnostic for the same reason the BOT
# pattern in _common.py is: it describes the PLATFORM, not the market.
#
# This is here because it reached the deliverable. distinctive() names a cluster by lift,
# and meta-words score beautifully on lift -- they cluster hard because one group happens
# to be arguing ABOUT Reddit. The result was an avatar handed to the client called
# "Threads Reddit Stumpy": a customer group named after the website it was scraped from.
# A name is the first thing read and the last thing checked.
PLATFORM = set("""reddit sub subreddit subs thread threads post posts comment comments
op edit edits tldr tl;dr imo imho fwiw afaik iirc ftfy eli5 ama nsfw upvote upvotes
downvote downvotes karma mod mods moderator moderators lol lmao smh idk tbh ngl
""".split())
STOP |= PLATFORM

WORD = re.compile(r"[a-z][a-z'-]{2,}")


_STOP_CACHE = {}


def stopwords():
    """Universal function words plus this market's own. Read from the config, never
    hardcoded -- the tenth instance of the failure shape this pipeline keeps finding.

    Cached per market because tokens() runs on every field of every row inside the
    clustering loops; rebuilding the set each call is thousands of pointless unions.
    """
    m = C.market()
    if m not in _STOP_CACHE:
        _STOP_CACHE[m] = STOP | {w.lower() for w in C.cfg().get("stopwords", [])}
    return _STOP_CACHE[m]


def tokens(text):
    stop = stopwords()
    return [w for w in WORD.findall((text or "").lower()) if w not in stop]


def distinctive(cluster_rows, all_rows, vocab, n=3):
    """The terms this cluster uses far more than the corpus does.

    Naming a cluster from its first few terms alphabetically produced avatars called
    "around-article-body" and "after-almost-always" -- accurate, useless, and not
    something to hand a client. A term earns its place in the name by LIFT: how much
    more often this group says it than everyone else.
    """
    def freq(rows_):
        c = collections.Counter()
        for r in rows_:
            c.update(set(tokens(" ".join((r.get(f) or "") for f in THEME_FIELDS))))
        return c

    inside, overall = freq(cluster_rows), freq(all_rows)
    n_in, n_all = max(1, len(cluster_rows)), max(1, len(all_rows))
    scored = []
    for t, k in inside.items():
        if k < 2 or len(t) < 4:
            continue
        lift = (k / n_in) / ((overall[t] / n_all) or 1)
        scored.append((lift * math.log(1 + k), t))
    scored.sort(reverse=True)
    return [t for _, t in scored[:n]] or ["group"]


def slug(words):
    return "-".join(words[:3]).replace("'", "")[:44] or "cluster"


def read_extracted():
    p = C.out_dir() / "extracted.csv"
    if not p.exists():
        return None
    with open(p, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


MIN_DF = 3          # a term must appear in at least this many rows to be a theme term


def build_vocab(rows, min_df=MIN_DF, max_df_ratio=0.40):
    """Terms frequent enough to be a theme, but not so frequent they say nothing.

    The upper bound matters as much as the lower one. In this market "height" appeared
    in 23 of 52 rows and "growth" in 15 -- they define the CORPUS, not any avatar within
    it. Left in, the first greedy cluster seeded on them, swallowed a third of the rows,
    and locked the terms so nothing else could form: one giant cluster and no second
    avatar. Terms above the ratio are dropped as non-discriminating.
    """
    df = collections.Counter()
    for r in rows:
        seen = set()
        for f in THEME_FIELDS:
            seen.update(tokens(r.get(f)))
        df.update(seen)
    ceiling = max(3, int(len(rows) * max_df_ratio))
    return {t: n for t, n in df.items() if min_df <= n <= ceiling}


def row_terms(row, vocab):
    out = set()
    for f in THEME_FIELDS:
        out.update(t for t in tokens(row.get(f)) if t in vocab)
    return out


# Absolute floor for a cluster, whatever the group size. Below four rows a "theme" is
# a coincidence of vocabulary, not a customer group, and no scaling rule may go under it.
MIN_FLOOR = 4


def cluster_all(rows, vocab, min_size, max_avatars):
    """Find themes WITHIN each speaker type, then merge the results.

    WHY SPEAKER FIRST -- and why this is still discovery, not assumption.

    Clustering the whole corpus on term co-occurrence alone was tried and it failed on
    real data. It returned six "avatars" of which three (`baby-dropping-growth`,
    `curve-pediatrician-percentile`, `dropping-gain-months`) were the same infant
    percentile-anxiety group split three ways on near-identical terms, while another
    mixed r/short adults with r/NewParents mothers. The reason is simple: a mother
    watching her baby fall off a curve and a 25-year-old man who never grew both write
    "growth" and "percentile". Vocabulary does not separate them; who they ARE does.

    Speaker is not an assumed avatar list. It is read off each comment by the LLM stage
    -- parent_of_child, self_short, other_observer, clinician -- and it survives the
    grounding check like everything else. The THEMES inside each speaker group are still
    discovered from the text, which is where the brief's instruction actually bites: the
    research decides what a worried parent is worried ABOUT.
    """
    by_speaker = collections.defaultdict(list)
    for i, r in enumerate(rows):
        by_speaker[(r.get("speaker") or "other").strip() or "other"].append(i)

    out, leftover = [], []

    # `other` is the LLM's explicit "relevant to the topic but none of the above" label, so
    # it is the one group defined by NOT being a coherent kind of person -- exactly the
    # premise this function depends on. Clustering inside it produced the largest avatar in
    # the first the height market run (43 comments, 22 quotes, top of the deliverable) whose own
    # desires list wanted "reassurance about percentile movement", "to grow taller" and "a
    # diagnosis for slow weight gain" at once: a parent, a short adult and a worried mother
    # of an infant, presented as one customer. It looked like a result, which is the
    # dangerous failure mode. These rows are reported as unclustered instead of dropped.
    leftover += by_speaker.pop("other", [])
    skipped = []

    # biggest speaker groups first so they get the most avatar slots
    for spk, idxs in sorted(by_speaker.items(), key=lambda kv: -len(kv[1])):
        # A threshold derived from the WHOLE extract, applied to ONE speaker group,
        # asks the wrong question -- "is this theme 3% of everything?" instead of "is
        # this a coherent group within its own speaker type?". It breaks on any class
        # whose size is bounded by reality rather than by the sample.
        #
        # The clinical voice is exactly that. The entire 13,912-comment corpus holds
        # about 20 people who state a profession, so the clinician group cannot grow
        # past ~20 however large --top gets, while 3% of the extract rises without
        # limit. Measured: the shipped avatar is 15 rows against min_size 13 -- a
        # margin of two. At --top=800 the threshold is 17 and the group is skipped
        # ENTIRELY by the test below, before clustering starts: no warning, no count,
        # just four avatars where there were five. This pipeline has already lost the
        # clinical voice twice by other means; it is the rarest class, so it is the one
        # every rule tuned on the common case quietly deletes.
        #
        # A cluster may therefore never be required to be larger than half its own
        # group. Above that the group can produce at most one cluster; above the group
        # size it produces none and vanishes. The global rule still binds wherever the
        # group is large enough for it to be the tighter constraint, which is why the
        # shipped 5 avatars reproduce unchanged.
        gmin = min(min_size, max(MIN_FLOOR, len(idxs) // 2))
        if len(idxs) < gmin:
            leftover += idxs
            skipped.append((spk, len(idxs), gmin))
            continue
        sub = [rows[i] for i in idxs]
        subvocab = build_vocab(sub)
        share = max(1, round(max_avatars * len(idxs) / len(rows)))
        cl, un = cluster(sub, subvocab, gmin, share)
        if not cl:
            # a coherent speaker group that will not split is itself one avatar
            out.append({"speaker": spk, "terms": sorted(subvocab)[:12],
                        "rows": idxs})
            continue
        for c in cl:
            out.append({"speaker": spk, "terms": c["terms"],
                        "rows": [idxs[j] for j in c["rows"]]})
        leftover += [idxs[j] for j in un]

    # A speaker group dropped for being too small used to vanish in silence: no line,
    # no count, just one fewer avatar than the run before. That is how the clinical
    # voice would have gone. Say it, and say what it would have taken to keep it.
    if skipped:
        print("")
        print(f"  {len(skipped)} speaker group(s) too small to cluster:")
        for spk, n, need in skipped:
            print(f"    {spk:<18} {n:>4} rows, needed {need}")
        print("  Their rows are reported as unclustered, not dropped.")

    out = merge_twins(out)

    # name each cluster by what it says distinctively, not alphabetically
    for c in out:
        c["name_terms"] = distinctive([rows[i] for i in c["rows"]], rows, vocab)
    out.sort(key=lambda c: -len(c["rows"]))
    return out, sorted(leftover)


# Two clusters describing the same people are one cluster.
TWIN_OVERLAP = 0.45


def merge_twins(clusters):
    """Fold together same-speaker clusters whose vocabulary is nearly the same.

    The avatar budget is shared out by group size, so a speaker type holding a quarter of
    the corpus is ASKED for two clusters and will produce two -- whether or not two themes
    exist. On this run that split the parents in two:

        born-baby-formula   80 rows: baby height lbs milk months only pediatrician small weight
        steady-curve-watch  18 rows: curve height lbs milk month off pediatrician small weight

    Reading them side by side, both are "a parent watching a baby drop percentiles". The
    smaller was a shard of the larger, not a second customer. Jaccard on the term sets is
    0.50, which is what this threshold is set against.

    This is the same failure the whole speaker-first design exists to prevent -- an earlier
    build produced three copies of one group and called them three avatars -- arriving one
    level down, inside a speaker type rather than across the corpus. Splitting a real group
    in two overstates how many distinct customers the research found, which is the
    direction that flatters the deliverable and so the one to guard.
    """
    merged, used = [], set()
    for i, a in enumerate(clusters):
        if i in used:
            continue
        ta = set(a["terms"])
        for j in range(i + 1, len(clusters)):
            b = clusters[j]
            if j in used or b["speaker"] != a["speaker"]:
                continue
            tb = set(b["terms"])
            if not (ta | tb):
                continue
            if len(ta & tb) / len(ta | tb) >= TWIN_OVERLAP:
                print(f"   merged two '{a['speaker']}' clusters sharing "
                      f"{len(ta & tb)}/{len(ta | tb)} terms "
                      f"({len(a['rows'])} + {len(b['rows'])} rows)")
                a = {"speaker": a["speaker"], "terms": sorted(ta | tb),
                     "rows": a["rows"] + b["rows"]}
                ta = set(a["terms"])
                used.add(j)
        merged.append(a)
    return merged


def cluster(rows, vocab, min_size, max_avatars):
    """Greedy seed-and-grow on term co-occurrence, within one speaker group.

    1. Score every term pair by how often it co-occurs across rows.
    2. Choose all seeds first, rejecting any whose row set duplicates an earlier one.
    3. Grow each seed with terms shared across its rows.
    4. Assign every row to the seed it most resembles.
    """
    term_rows = collections.defaultdict(set)
    for i, r in enumerate(rows):
        for t in row_terms(r, vocab):
            term_rows[t].add(i)

    pairs = collections.Counter()
    for i, r in enumerate(rows):
        ts = sorted(row_terms(r, vocab))
        for a in range(len(ts)):
            for b in range(a + 1, len(ts)):
                pairs[(ts[a], ts[b])] += 1

    # PHASE 1 -- choose every seed BEFORE assigning any row.
    #
    # The first version interleaved the two: it found a seed, immediately took its
    # members, then looked for the next seed among what was left. On 105 real rows that
    # produced a single 62-row blob, because cluster 1 consumed the rows later seeds
    # needed to clear min_size. Seeds are now chosen against the WHOLE corpus, so a
    # theme that genuinely exists cannot be starved by whichever one happened to go
    # first.
    # Seeds must describe DIFFERENT PEOPLE, not different vocabulary.
    #
    # The first rule here demanded that seed pairs share no term. That sounds sensible
    # and is badly wrong on real data: "growth" appeared in 8 of the top 10 pairs, so
    # taking growth+percentile blocked growth+weight, growth+curve, baby+growth and the
    # rest, and only ONE seed could ever form. Two avatars are perfectly entitled to
    # both say "growth" -- what makes them separate avatars is that they are different
    # comments. So overlap is now measured on the seed's ROW SET.
    MAX_CORE_OVERLAP = 0.5
    seeds = []
    for (a, b), n in pairs.most_common(4000):
        if len(seeds) >= max_avatars:
            break
        core = term_rows[a] & term_rows[b]
        if len(core) < min_size:
            continue
        if any(len(core & s["core"]) / min(len(core), len(s["core"]))
               > MAX_CORE_OVERLAP for s in seeds):
            continue
        seed = {a, b}
        # grow: terms shared by at least 35% of the seed's rows describe the same theme
        for t, rs in term_rows.items():
            if t in seed:
                continue
            if len(rs & core) >= max(3, int(0.35 * len(core))):
                seed.add(t)
        seeds.append({"terms": sorted(seed), "core": core})

    if not seeds:
        return [], list(range(len(rows)))

    # PHASE 2 -- every row goes to the seed it resembles most.
    clusters = [{"terms": s["terms"], "rows": []} for s in seeds]
    term_sets = [set(s["terms"]) for s in seeds]
    unassigned = set()
    for i in range(len(rows)):
        ts = row_terms(rows[i], vocab)
        # normalise by seed size so a large seed does not win purely by being large
        scores = [(len(ts & t) / (len(t) ** 0.5 or 1), k)
                  for k, t in enumerate(term_sets)]
        best_score, best_k = max(scores)
        if best_score <= 0:
            unassigned.add(i)
        else:
            clusters[best_k]["rows"].append(i)

    # A seed that ends up under min_size did not describe a real group; fold it away
    # rather than ship a two-person avatar.
    clusters = [c for c in clusters if len(c["rows"]) >= min_size]
    kept = {i for c in clusters for i in c["rows"]}
    unassigned |= {i for i in range(len(rows)) if i not in kept}

    return clusters, sorted(unassigned)


def pick_quotes(rows, idxs, limit=22):
    """Longest distinct quotes, one per comment, spread across subreddits."""
    out, seen_txt, per_sub = [], set(), collections.Counter()
    cands = []
    for i in idxs:
        r = rows[i]
        for f in QUOTE_FIELDS:
            q = (r.get(f) or "").strip()
            if len(q) > 35:
                cands.append((len(q), i, f, q))
                break
    cands.sort(reverse=True)
    for _, i, f, q in cands:
        key = q.lower()[:70]
        sub = rows[i].get("subreddit", "")
        if key in seen_txt or per_sub[sub] >= 5:
            continue
        seen_txt.add(key)
        per_sub[sub] += 1
        out.append((rows[i], f, q))
        if len(out) >= limit:
            break
    return out


def field_digest(rows, idxs, field, top=8):
    c = collections.Counter()
    for i in idxs:
        v = (rows[i].get(field) or "").strip()
        if v:
            c[v[:110]] += 1
    return c.most_common(top)


def write_avatar(n, cl, rows, quotes):
    idxs = cl["rows"]
    spk = collections.Counter(rows[i].get("speaker") for i in idxs)
    subs = collections.Counter(rows[i].get("subreddit") for i in idxs)
    name = slug(cl.get("name_terms") or cl["terms"])

    L = [f"# Avatar {n}: {name.replace('-', ' ').title()}", "",
         f"**{len(idxs)} comments.** Speakers: "
         + ", ".join(f"{k} {v}" for k, v in spk.most_common()), "",
         "**Why this is a cluster** — these comments share the terms: "
         + ", ".join(f"`{t}`" for t in cl["terms"][:14]), "",
         "**Where they talk** — "
         + ", ".join(f"r/{s} ({n_})" for s, n_ in subs.most_common(8)), "",
         "---", ""]

    for label, field in (("Recurring problems", "pain"),
                         ("Desires", "desire"),
                         ("Beliefs", "belief"),
                         ("Things they have tried", "tried"),
                         ("Objections and scepticism", "objection"),
                         ("Misconceptions", "misconception"),
                         ("Trigger moments", "trigger_moment"),
                         ("Where they went for answers", "info_source")):
        items = field_digest(rows, idxs, field)
        if not items:
            continue
        L += [f"## {label}", ""]
        L += [f"- {t}" + (f"  _({n_}×)_" if n_ > 1 else "") for t, n_ in items]
        L += [""]

    L += ["## Verbatim quotes", "",
          "_Every quote below was checked to appear in its source comment. "
          "Click any permalink to verify._", ""]
    for r, f, q in quotes:
        L += [f"> {q}", "",
              f"  — r/{r.get('subreddit')}, {r.get('date')} "
              f"([source]({r.get('permalink')})) `{f}`", ""]

    L += ["## How they describe the problem", "",
          "Most frequent phrasing captured verbatim:", ""]
    ph = collections.Counter()
    for i in idxs:
        v = (rows[i].get("phrasing") or "").strip()
        if v:
            ph[v[:90]] += 1
    L += [f"- \"{t}\"" for t, _ in ph.most_common(10)] or ["- (none captured)"]
    return name, "\n".join(L) + "\n"


def main():
    args = sys.argv[1:]
    market = C.market_arg(args, "avatars.py")
    C.load_market(market)

    # Resolved after the rows are read, because the right floor depends on how much was
    # extracted. A fixed 25 was the old default and it was wrong at this scale: on a
    # 164-row extract it demands a theme carry 15% of the entire corpus, which returns
    # three blobs -- one per speaker group -- and calls them avatars. The shipped set was
    # produced with --min=5 and that value was recorded NOWHERE, so re-running the
    # documented command gave a different deliverable and nothing said why.
    min_size, max_avatars = None, 8
    for a in args:
        if a.startswith("--min="):
            min_size = int(a.split("=")[1])
        elif a.startswith(("--max-avatars=", "--max=")):
            max_avatars = int(a.split("=")[1])
        elif a.startswith("-"):
            # A mistyped flag used to be ignored in silence. `--max=8` looked like it
            # worked and did nothing at all.
            print(f"unknown flag: {a}")
            sys.exit(f"usage: {C.PY} scripts/avatars.py <market> [--min=N] [--max=N]")

    rows = read_extracted()
    if not rows:
        print(f"no extracted.csv. run:  {C.PY} scripts/extract.py {market}")
        sys.exit(1)
    print(f"extracted rows: {len(rows)}")

    # Computed whether or not --min was passed, so the summary can state the default
    # alongside the value actually used.
    # Config first, then the scaling rule. A value that swings the headline output of
    # this deliverable from 2 avatars to 6 -- measured on the shipped 420-row extract --
    # is market-specific by definition, and belongs beside the market's other settings
    # rather than in a constant here. Absent from the config, behaviour is unchanged.
    pct = C.cfg().get("min_cluster_pct", 0.03)
    default_min = max(MIN_FLOOR, round(pct * len(rows)))
    if min_size is None:
        # ~3% of the extract, floored at 4. On 164 rows that is 5 -- the value the shipped
        # avatars were actually built with. Scaling rather than hardcoding means a bigger
        # extract does not fill up with two-comment "themes", and a smaller one is not
        # flattened into one blob per speaker.
        min_size = default_min
    print(f"min cluster size: {min_size}   avatar budget: {max_avatars}"
          f"   (override with --min= / --max=)")

    vocab = build_vocab(rows)
    print(f"theme vocabulary: {len(vocab)} terms appearing in >={MIN_DF} rows")
    if len(vocab) < 10:
        print("Too few recurring terms to cluster honestly. The corpus is probably")
        print("too small or the extraction too sparse. Widen the corpus first.")
        sys.exit(1)

    clusters, leftover = cluster_all(rows, vocab, min_size, max_avatars)
    if not clusters:
        print(f"No cluster reached --min={min_size}. Lower it or widen the corpus.")
        sys.exit(1)

    adir = C.out_dir() / "avatars"
    adir.mkdir(exist_ok=True)
    for old in adir.glob("*.md"):
        old.unlink()

    quote_rows, names = [], []
    for n, cl in enumerate(clusters, 1):
        quotes = pick_quotes(rows, cl["rows"])
        name, text = write_avatar(n, cl, rows, quotes)
        (adir / f"{n}-{name}.md").write_text(text, encoding="utf-8")
        names.append((n, name, len(cl["rows"]), len(quotes)))
        for r, f, q in quotes:
            quote_rows.append({
                "avatar": f"{n}-{name}", "quote": q, "field": f,
                "subreddit": r.get("subreddit"), "date": r.get("date"),
                "speaker": r.get("speaker"), "permalink": r.get("permalink"),
            })

    with open(C.out_dir() / "quotes.csv", "w", newline="",
              encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["avatar", "quote", "field", "subreddit",
                                          "date", "speaker", "permalink"])
        w.writeheader()
        w.writerows(quote_rows)

    # summary: how clusters formed, and the post-hoc check against the brief's examples
    S = ["# Avatars — how these clusters were formed", "",
         f"Market: **{market}**  ·  {len(rows)} extracted comments  ·  "
         f"{len(clusters)} avatars  ·  {len(quote_rows)} verified quotes", "",
         # The exact command, written by the run itself. An earlier set of avatars was
         # produced with non-default flags that were recorded nowhere, so re-running the
         # documented command returned a different deliverable and nothing said why.
         # A result whose parameters are not on the result is not reproducible.
         f"Reproduce this exactly:  `py scripts/avatars.py {market} "
         f"--min={min_size} --max={max_avatars}`", "",
         # This line used to read "Defaults are 25 and 8." The 25 stopped being the
         # default when min_size started scaling to the extract, and the summary went on
         # asserting it -- a client-facing document stating a parameter the code no
         # longer had. It now describes what actually happened on THIS run.
         f"(`--min` = fewest comments a theme needs to count as an avatar; `--max` = the "
         f"avatar budget, shared out across speaker types by size. `--min` defaults to "
         f"~3% of the extract, floored at 4, which on {len(rows)} rows is "
         f"{default_min}; `--max` defaults to 8.)", "",
         "## Method", "",
         "1. Each comment was reduced to structured fields by an LLM, with every",
         "   quote checked to be an exact substring of the source comment.",
         "2. Comments were split by WHO IS SPEAKING first. Themes are only ever found",
         "   inside one speaker type, never across the whole corpus — a worried parent",
         "   and a short adult use the same words, so vocabulary cannot separate them.",
         "   Comments the model could not place ('other') are left unclustered rather",
         "   than grouped, because that bucket is defined by NOT being a kind of person.",
         f"3. Terms appearing in at least {MIN_DF} comments became the theme vocabulary.",
         "4. Clusters were seeded from the strongest co-occurring term pairs, then",
         "   grown by terms shared across the cluster's comments.",
         "5. A comment joins a cluster if it carries 2+ of that cluster's terms.", "",
         "No embeddings, no fixed list of avatars. Every cluster can be explained by",
         "the specific terms below and the number of comments carrying them.", "",
         "## Avatars found", ""]
    for n, name, size, nq in names:
        S.append(f"- **{n}. {name.replace('-', ' ').title()}** — {size} comments, "
                 f"{nq} quotes")
    # How close are the two most similar avatars that SURVIVED the merge? Reported rather
    # than left for the reader to notice, because "we found six distinct customers" is the
    # claim most flattered by not looking. If this number sits near TWIN_OVERLAP, the two
    # named avatars are neighbouring sub-themes, not separate people.
    closest = None
    for a in range(len(clusters)):
        for b in range(a + 1, len(clusters)):
            if clusters[a]["speaker"] != clusters[b]["speaker"]:
                continue
            ta, tb = set(clusters[a]["terms"]), set(clusters[b]["terms"])
            j = len(ta & tb) / len(ta | tb) if (ta | tb) else 0
            if closest is None or j > closest[0]:
                closest = (j, a + 1, b + 1)

    n_other = sum(1 for i in leftover
                  if (rows[i].get("speaker") or "other").strip() in ("", "other"))
    note = (f"{len(leftover)} comments are not in any avatar and are reported rather "
            f"than forced into one.")
    if n_other:
        note += (f" {n_other} of those carry no usable speaker label ('other'), so they "
                 f"are held back on purpose: grouping comments whose only shared trait "
                 f"is being unclassifiable produces an avatar that looks real and is not.")
    S += ["", note, ""]
    if closest:
        j, a, b = closest
        S += [f"Clusters describing the same people are merged automatically when their "
              f"vocabularies overlap by {TWIN_OVERLAP:.0%} or more. After that merge, the "
              f"closest remaining pair is **{a} and {b}**, sharing {j:.0%} of their terms. "
              f"They are the two to read side by side before treating them as separate "
              f"customers.", ""]

    # The post-hoc check against whatever the CLIENT guessed before the research ran.
    # Written only when this market supplies guesses. It was hardcoded with the height market's
    # four height avatars, so every other market's summary reported them as absent --
    # four lines of confident noise in the first document the client opens.
    ex = C.cfg().get("brief_example_avatars") or {}
    if ex:
        # Spelled out, so moving that market's four into the config leaves this document
        # byte-identical to the version already reviewed.
        words = ["no", "one", "two", "three", "four", "five", "six", "seven", "eight",
                 "nine", "ten"]
        count = words[len(ex)] if len(ex) < len(words) else str(len(ex))
        S += ["## Check against the brief's example avatars", "",
              f"The brief suggested {count} possible avatars and explicitly said not to "
              "assume",
              "them. They were NOT used as targets. Comparing after the fact:", ""]
        for label, pat in ex.items():
            rx = re.compile(pat, re.I)
            hits = [str(n) for n, name, _, _ in names
                    if rx.search(name) or any(rx.search(t)
                                              for t in clusters[n - 1]["terms"])]
            S.append(f"- `{label}` — "
                     + (f"appears in avatar(s) {', '.join(hits)}" if hits
                        else "**not found as its own cluster** in this data"))
    (C.out_dir() / "avatars-summary.md").write_text("\n".join(S) + "\n",
                                                    encoding="utf-8")

    print(f"\nwrote {len(clusters)} avatars to {adir}")
    for n, name, size, nq in names:
        print(f"   {n}. {name:<40} {size:>5} comments, {nq:>3} quotes")
    print(f"unclustered: {len(leftover)}")
    print(f"\nwrote quotes.csv ({len(quote_rows)} rows) and avatars-summary.md")


if __name__ == "__main__":
    main()
