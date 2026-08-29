"""Shared config, HTTP and text helpers for the Reddit -> avatar pipeline.

Originally built for a single-brand corpus (Girls Gone Bible, 2026-08-14); generalised
2026-08-23 so the market lives in markets/<name>.json and this code holds no brand,
topic or subreddit knowledge at all. The pre-generalisation version is kept at
reference/_common.ggb-original.py.

Design notes carried over from the original build:
- Every response is cached to out/<market>/raw/ keyed by a stable hash of the URL. A
  cached page is never re-fetched, so an interrupted run resumes and re-analysis is free.
  This matters because PullPush has documented outages.
- Both archives are polite-use community services run by volunteers. Pace deliberately,
  back off hard, and identify honestly in the User-Agent.
"""

import hashlib
import html
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MARKETS = ROOT / "markets"

# Written by the installer into an installed copy. Its only job is to let the code
# know it is a tool rather than a checkout, so it can refuse to write a run into
# itself. Absent in the source tree, where writing to out/ is correct.
INSTALL_MARKER = ".installed-copy"

# The launcher name to PRINT in the "run this next" hints. `py` is the Windows
# launcher and does not exist on macOS or Linux, so a hardcoded "py scripts/..."
# is a command the reader cannot run -- at every single stage boundary, which is
# exactly where they are copying and pasting. sys.executable would be correct but
# prints an absolute path nobody wants to read.
PY = "py" if sys.platform == "win32" else "python3"


def workspace():
    """Where a run READS its market's own files from, and WRITES everything to.

    Defaults to ROOT, so running from a checkout behaves exactly as it always has
    and every path in the documentation stays correct.

    AVATAR_WORKSPACE overrides it. That exists for one reason: when these scripts are
    installed as an agent skill, they sit in a folder the agent must not write to, and
    a run must not leave its 64,083-comment cache inside the installed tool. 292 MB of
    scrape output was once found sitting inside delivery/ for exactly that reason --
    the scripts were run from where they lived, so that is where the output went.

    Reads FALL BACK to ROOT, writes never do. So a workspace can hold nothing but a
    new market's config and still use the shipped prompts, while its out/ and its
    batches stay in the workspace where the operator can see them.
    """
    override = os.environ.get("AVATAR_WORKSPACE")
    if override:
        return Path(override)
    # Installed as a tool somewhere, with nobody having said where the run should live.
    # Defaulting to ROOT here means writing a 64,000-comment cache into the tool itself,
    # which is not hypothetical: 292 MB of scrape output was found sitting inside a
    # deliverable for exactly this reason. Refuse instead of quietly doing it.
    #
    # Detected by a marker file the installer writes, NOT by sniffing the path for
    # '.claude/skills'. Path-sniffing only works for one install location, and the
    # guard silently stops guarding the moment somebody installs anywhere else --
    # a safety check that turns itself off on an unfamiliar machine is worse than none.
    if (ROOT / INSTALL_MARKER).exists():
        raise SystemExit(
            "AVATAR_WORKSPACE is not set, and this is an installed copy of the tool.\n"
            f"  installed at: {ROOT}\n\n"
            "A run must not write its output into the tool itself. Set the variable to\n"
            "the folder the run should live in, then try again:\n\n"
            "  Windows        set AVATAR_WORKSPACE=C:\\path\\to\\runs\\<market>\n"
            "  macOS / Linux  export AVATAR_WORKSPACE=/path/to/runs/<market>")
    return ROOT


def market_arg(args, script):
    """The market named on the command line, or a usage error.

    Six scripts defaulted this to "the height market" -- the example market -- so omitting the
    argument did not fail, it quietly ran against somebody else's corpus. Harmless while
    one market existed; a silent wrong answer the moment a second one did, and worse
    under a skill, where an agent that forgets the argument gets a confident result about
    the wrong brand rather than an error.

    Nothing about which markets exist belongs in a script, so there is no default.
    """
    market = next((a for a in args if not a.startswith("-")), None)
    if market:
        return market
    avail = sorted({p.stem for d in (workspace() / "markets", MARKETS)
                    for p in d.glob("*.json")})
    raise SystemExit(f"usage: {PY} scripts/{script} <market> [options]\n"
                     f"markets available: {', '.join(avail) or '(none)'}")


def find(*parts):
    """A path in the workspace if it exists there, otherwise the shipped one."""
    here = workspace().joinpath(*parts)
    return here if here.exists() else ROOT.joinpath(*parts)

# Arctic Shift is run by volunteers and asks callers to identify themselves honestly.
# Set REDDIT_AVATARS_CONTACT to your own email or project URL before running a sweep --
# without it you are an anonymous scraper, and with somebody else's address you are worse
# than anonymous. The default deliberately says who you are NOT.
UA = ("reddit-avatars/1.0 (contact: "
      + os.environ.get("REDDIT_AVATARS_CONTACT", "unset -- set REDDIT_AVATARS_CONTACT")
      + ")")

# Both numbers were raised in response to real refusals on 2026-08-23, not guessed:
#   pullpush 1.2 -> 2.5s  after sustained 429s during design probing. Moot now (PullPush
#                         no longer serves scripts at all) but kept for the record.
#   arctic   2.0 -> 3.0s  after a 429 mid-sweep. Arctic Shift is now the ONLY source, so
#                         losing it the way PullPush was lost would leave the pipeline
#                         with nothing. Err slow.
# The original pacing was tuned for one brand sweep, not for repeated topic-wide runs.
PACE = {"pullpush": 2.5, "arctic": 3.0}
_last_hit = {}

_CFG = None
_MARKET = None


# --- market config ------------------------------------------------------------
def load_market(name):
    """Read markets/<name>.json and compile its regexes once."""
    global _CFG, _MARKET
    path = find("markets", f"{name}.json")
    if not path.exists():
        avail = sorted({p.stem for d in (workspace() / "markets", MARKETS)
                        for p in d.glob("*.json")})
        raise SystemExit(f"No market config '{name}'. Available: {avail or '(none)'}")
    conf = json.loads(path.read_text(encoding="utf-8"))

    conf["_rx"] = {
        "topic": re.compile(conf["relevance"]["topic"], re.I),
        "person": re.compile(conf["relevance"]["person"], re.I),
        "exclude": re.compile(conf["exclude"], re.I),
        # dict order is load-bearing: clinician, then parent_of_child, then
        # other_observer, then self_short. Set in the config file, not here.
        "speaker": [(k, re.compile(v, re.I)) for k, v in conf["speaker"].items()],
    }
    conf["_tier_of"] = {s.lower(): t for t, subs in conf["tiers"].items() for s in subs}
    conf["_exclude_subs"] = {s.lower() for s in conf.get("exclude_subs", [])}

    _CFG, _MARKET = conf, name
    out_dir().mkdir(parents=True, exist_ok=True)
    raw_dir().mkdir(parents=True, exist_ok=True)
    return conf


def cfg():
    if _CFG is None:
        raise RuntimeError("load_market() must be called before cfg()")
    return _CFG


def market():
    return _MARKET


def out_dir():
    return workspace() / "out" / _MARKET


def prompt_for(stage):
    """The prompt file for this stage AND this market.

    Prompts were a single shared file per stage, and both were written for the height
    market -- relevance.txt opens "a customer-research project about CHILD AND TEEN
    HEIGHT GROWTH". Running a hair-loss market would have sent its comments to a filter
    asking whether they are about a child's height, and every one would have been
    rejected as irrelevant. A clean run, an empty corpus, no error.

    That is the same shape as the hardcoded speaker set and the the height market-only reject
    reason: the CONFIG is market-agnostic, the assets around it were not. So:

        prompts/<stage>-<market>.txt   preferred, market's own
        prompts/<stage>.txt            fallback

    Every prompt must declare "# MARKET: <name>" on its first line, and selftest fails
    when the resolved prompt was written for a different market. A fallback is allowed;
    a SILENT fallback to someone else's prompt is not.
    """
    own = find("prompts", f"{stage}-{_MARKET}.txt")
    return own if own.exists() else find("prompts", f"{stage}.txt")


def prompt_market(path):
    """The market a prompt file declares, or None if it declares nothing."""
    try:
        first = path.read_text(encoding="utf-8").lstrip().splitlines()[0]
    except (OSError, IndexError):
        return None
    return first.split("# MARKET:", 1)[1].strip() if "# MARKET:" in first else None


def raw_dir():
    return out_dir() / "raw"


# --- text ---------------------------------------------------------------------
_QUOTES = {
    "’": "'", "‘": "'", "“": '"', "”": '"',
    "–": "-", "—": "-", " ": " ",
}


def norm(text):
    """Normalise a Reddit body before ANY regex touches it.

    Not cosmetic. Two failures were measured on real data during design:
      * a curly-apostrophe "I<U+2019>m 5'2" misses every self_short pattern written
        with a straight quote;
      * live PullPush bodies arrive carrying HTML entities such as &gt;.
    Both silently shrink the corpus rather than erroring, which is precisely the failure
    mode this pipeline exists to avoid.
    """
    if not text:
        return ""
    text = html.unescape(text)
    for bad, good in _QUOTES.items():
        text = text.replace(bad, good)
    return " ".join(text.split())


def text_of(item):
    return norm(" ".join(filter(None, [item.get("body"), item.get("title"),
                                       item.get("selftext")])))


def tier_of(subreddit):
    return cfg()["_tier_of"].get((subreddit or "").lower(), "other")


# Moderator bots and automod boilerplate. Market-agnostic -- this is Reddit furniture,
# not anything a market config should have to know about.
#
# Found the hard way: r/AskDocs posts an identical "your post has been removed due to
# insufficient demographic information" message on every rejected thread, and it names
# "height & weight" and "your age", so it satisfies topic AND person perfectly. After a
# targeted top-up of the clinical subreddits, 175 copies of that ONE message made up 26%
# of the entire clinical tier -- the seam with the best material in the market. Sorting
# candidates by length then floats it to the very top.
BOT = re.compile(
    r"your post has been removed|automoderator|i am a bot|beep boop|"
    r"this action was performed automatically|please contact the moderators|"
    r"submit a new post|has been automatically removed|"
    r"if you have any questions or concerns", re.I)


def is_bot(item):
    return bool(BOT.search(norm(item.get("body") or "")))


def is_relevant(item):
    """Layer 1 of the two-layer filter: free, and cuts most of the corpus.

    Requires a topic term AND a person term, and no excluded idiom. Deliberately leaky
    in the permissive direction -- layer 2 (the LLM pass) removes the survivors, such as
    the r/ottawa "my son is neurodiverse / factory growth" false positive found live.
    """
    conf = cfg()
    if (item.get("subreddit") or "").lower() in conf["_exclude_subs"]:
        return False
    if is_bot(item):
        return False
    t = text_of(item)
    if not t or conf["_rx"]["exclude"].search(t):
        return False
    return bool(conf["_rx"]["topic"].search(t) and conf["_rx"]["person"].search(t))


def classify(item):
    """-> clinician | parent_of_child | other_observer | self_short | noise

    Order is load-bearing and is set by the config file, not by this function.
    """
    t = text_of(item)
    for name, rx in cfg()["_rx"]["speaker"]:
        if rx.search(t):
            return name
    return "noise"


def ts_of(item):
    """created_utc arrives as int OR str depending on the archive and the record."""
    try:
        return int(float(item.get("created_utc")))
    except (TypeError, ValueError):
        return None


def in_window(item):
    """Drop anything older than the market's recency window."""
    import datetime as dt
    ts = ts_of(item)
    since = cfg().get("since")
    if not ts or not since:
        return True
    floor = dt.datetime.fromisoformat(since).replace(tzinfo=dt.UTC).timestamp()
    return ts >= floor


# --- http ---------------------------------------------------------------------
def _throttle(source):
    gap = PACE.get(source, 2.0)
    wait = gap - (time.time() - _last_hit.get(source, 0.0))
    if wait > 0:
        time.sleep(wait)
    _last_hit[source] = time.time()


def _cache_path(url):
    h = hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]
    host = "pp" if "pullpush" in url else "as"
    return raw_dir() / f"{host}_{h}.json"


def fetch(url, source, max_retries=5, use_cache=True, max_422=2):
    """GET a JSON endpoint with caching, pacing and backoff.

    Returns the parsed 'data' list, or None if the endpoint gave up. A None return is a
    real outcome the caller must handle -- one dead page must not kill the sweep.

    max_422 is a PARAMETER, not a constant, and that is the point. In the original build
    a 422 surviving two retries was treated as permanent, because Arctic Shift's comment
    body-search 422s unconditionally. But posts?query= was measured on 2026-08-23 to be
    INTERMITTENT: it fails bare and succeeds with backoff. Keeping the short leash there
    would silently drop real subreddits from the sweep, so query-shaped calls pass a
    higher max_422.

    CAUTION, found the hard way during the first live sweep: max_422 is capped by
    max_retries, because both are counted inside the same loop. Passing max_422=6 with
    the default max_retries=5 does nothing at all -- the loop exits on retries first and
    the 422 budget never fires. A caller that wants more patience on 422 must raise BOTH.
    Asserted below so the combination cannot silently be a no-op again.
    """
    if max_422 >= max_retries:
        raise ValueError(
            f"max_422={max_422} is unreachable with max_retries={max_retries}; "
            f"raise max_retries above max_422 or the budget is dead logic")
    cp = _cache_path(url)
    if use_cache and cp.exists():
        try:
            return json.loads(cp.read_text(encoding="utf-8")).get("data")
        except (json.JSONDecodeError, OSError):
            cp.unlink(missing_ok=True)  # corrupt cache entry, refetch

    delay, n_422 = 3.0, 0
    for _attempt in range(max_retries):
        _throttle(source)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=90) as r:
                payload = json.loads(r.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as e:
            if e.code == 422:
                n_422 += 1
                if n_422 > max_422:
                    print(f"    [422 x{n_422}] giving up: {url[:80]}")
                    return None
            # 429 means we are the problem, not the server. Back off far harder than a
            # transient 5xx -- these are volunteer-run archives, and sustained probing
            # during design drew exactly this response from PullPush.
            wait = delay * (4 if e.code == 429 else 1)
            if e.code in (422, 429, 500, 502, 503, 504):
                print(f"    [{e.code}] backoff {wait:.0f}s  ({url[:80]})")
                time.sleep(wait)
                delay *= 2
                continue
            print(f"    [HTTP {e.code}] giving up: {url[:80]}")
            return None
        # OSError, not URLError. MEASURED FAILURE, 2026-08-29: a quietude discover.py sweep
        # died at keyword subreddit 10 of 22 after 2.5 hours on
        #   ConnectionResetError: [WinError 10054] connection forcibly closed by the remote host
        # raised from inside r.read() -- AFTER urlopen() had already returned a response.
        # urllib only wraps failures while ESTABLISHING a connection; once the response
        # object exists, a mid-body drop comes straight up through http.client/socket/ssl
        # with nothing wrapping it. And ConnectionResetError is NOT a URLError -- the two are
        # SIBLINGS under OSError -- so it matched no handler, escaped fetch(), and killed the
        # process, in flat contradiction of this function's own docstring ("one dead page must
        # not kill the sweep"). OSError covers URLError and the whole socket family at once.
        # IncompleteRead is listed separately because a truncated chunked body is the same
        # failure with a different symptom and is NOT an OSError, so it would escape too.
        # THE HTTPError CLAUSE ABOVE MUST STAY ABOVE THIS ONE: HTTPError subclasses URLError
        # subclasses OSError, so if this clause ever moves first, every 422/429 silently loses
        # its budget and its 4x backoff. That would be a worse bug than the one this fixes.
        except (OSError, http.client.IncompleteRead, json.JSONDecodeError) as e:
            print(f"    [{type(e).__name__}] backoff {delay:.0f}s")
            time.sleep(delay)
            delay *= 2
            continue

        # Both APIs signal soft failure in-body with HTTP 200.
        if isinstance(payload, dict) and payload.get("error"):
            print(f"    [api error] {payload['error']} -- backoff {delay:.0f}s")
            time.sleep(delay)
            delay *= 2
            continue

        data = payload.get("data") if isinstance(payload, dict) else payload
        if data is None:
            return None
        cp.write_text(json.dumps({"url": url, "data": data}), encoding="utf-8")
        return data

    print(f"    [exhausted retries] {url[:80]}")
    return None


def q(params):
    return urllib.parse.urlencode(params, quote_via=urllib.parse.quote)


def record_run(stage, **params):
    """Append this stage's parameters to out/<market>/run-manifest.json.

    A result whose parameters are not written down is not reproducible, and this project
    has now lost hours to that twice. The shipped avatars were built with `--min=5`,
    recorded nowhere, so re-running the documented command returned a different
    deliverable and nothing explained why. `--top=600` had exactly the same shape: it
    lives only in whoever typed it, it silently decides which 600 of 13,912 comments the
    model ever sees, and omitting it on --collect makes the row set diverge from the
    batches that were actually answered.

    Written per stage rather than per run because the stages are run separately, days
    apart, and often half from the CLI and half from the dashboard.
    """
    import datetime as dt
    p = out_dir() / "run-manifest.json"
    try:
        man = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except (json.JSONDecodeError, OSError):
        man = {}
    man["market"] = _MARKET
    man.setdefault("stages", {})[stage] = dict(
        params, at=dt.datetime.now(dt.UTC).isoformat(timespec="seconds"))
    p.write_text(json.dumps(man, indent=2), encoding="utf-8")


def run_params(stage):
    """What a previous run of this stage recorded, or {}."""
    man = load("run-manifest.json", {}) or {}
    return (man.get("stages") or {}).get(stage, {})


def load(name, default=None):
    p = out_dir() / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def save(name, obj):
    out_dir().mkdir(parents=True, exist_ok=True)
    (out_dir() / name).write_text(json.dumps(obj, indent=2), encoding="utf-8")
