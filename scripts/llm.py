"""Shared LLM batching for the two judgement stages (relevance, extraction).

Two paths, deliberately:

  PASTE (default)  Writes numbered batch files. Works with any Claude/ChatGPT
                   subscription: open the file, paste it, save the reply back. No API
                   key, no new spend, nothing to install.
  API  (--api)     Same batches, sent automatically. Needs ANTHROPIC_API_KEY.

The paste path exists because the person who has to run this is a copywriter, not an
engineer, and requiring an API key is a real chance of the deliverable never being used.
The API path exists because pasting 40 files is close to the manual drudgery the whole
system was built to remove.

BATCH COUNT IS A HARD CONSTRAINT, NOT A DETAIL. The brief explicitly rejects
"manually open 100 Reddit tabs and copy/paste every comment one at a time". A paste path
needing 40 pastes is adjacent to the thing that was rejected. Target is <= 12 per stage;
batch_rows() reports the count so it can never quietly drift upward.
"""

import json
import os
import sys
import urllib.error
import urllib.request

# Characters per batch. 60_000 was the first guess and it was far too conservative: at
# 2,500 comments it produced 29 batches against a 12-paste target, which is the manual
# drudgery this system exists to remove. Raised to 180_000 (~45k tokens), which both
# claude.ai and ChatGPT accept in a single paste and which fits one API call comfortably.
# Measured: 2,500 comments -> ~11 batches.
BATCH_CHARS = 180_000
MAX_PASTES_TARGET = 12

API_URL = "https://api.anthropic.com/v1/messages"
MODEL = "claude-sonnet-4-5-20250929"


def batch_rows(rows, to_text, budget=BATCH_CHARS):
    """Group rows into batches under a character budget. Returns list of row-lists."""
    batches, cur, size = [], [], 0
    for r in rows:
        t = to_text(r)
        if cur and size + len(t) > budget:
            batches.append(cur)
            cur, size = [], 0
        cur.append(r)
        size += len(t)
    if cur:
        batches.append(cur)
    return batches


def report_batches(stage, batches, rows, writing=False, market="<market>"):
    """Report the batch count, and REFUSE to write an unusable number of them.

    This printed a NOTE and carried on. The default path then produced 26 relevance
    pastes and 24 extract pastes -- 50 against a stated target of 12, four times the
    limit this module documents as a hard constraint, with nothing but a line of text
    between the user and it. The brief explicitly rejects "manually open 100 Reddit tabs
    and copy/paste every comment one at a time"; a 50-paste workflow is adjacent to the
    thing that was rejected.

    A warning nobody can act on is not a safeguard. `writing` is passed only on the path
    that actually writes batch files, so --collect and --api are never blocked.
    """
    from _common import PY
    n = len(batches)
    print(f"{stage}: {len(rows)} rows -> {n} batches")
    if n <= MAX_PASTES_TARGET:
        return n
    if not writing:
        print(f"  NOTE: {n} pastes exceeds the {MAX_PASTES_TARGET}-paste target.")
        return n

    suggested = max(1, int(len(rows) * MAX_PASTES_TARGET / n))
    # The operator is either in a terminal or looking at the browser page, and the two
    # need different instructions. Telling a browser user to type a command they cannot
    # type turns a guard into a dead end -- the sample-size box that sets exactly this
    # value is on screen in front of them. ui.py passes --from-ui; inferring it from
    # isatty() would also fire when a terminal user redirects output to a log, and they
    # would get browser instructions for a browser they never opened.
    from_ui = "--from-ui" in sys.argv
    print(f"\n{'!' * 60}")
    print(f"REFUSING: {n} pastes, against a {MAX_PASTES_TARGET}-paste target.")
    print("This is the manual drudgery the system exists to remove. Pick one:")
    if from_ui:
        # Only offer what the page can actually do. An earlier version of this branch
        # told the reader to "tick the API option for this step" -- there is no such
        # control, and ui.py passes no --api anywhere. Following it meant restarting
        # the page, hunting for a tick box that does not exist, and ending up with
        # worse information than the terminal message gives. A guard that invents an
        # escape hatch is worse than one that admits there is not one.
        print(f"\n  1. Read a sample instead (recommended):")
        print(f"       Set the sample-size box to {suggested:,} and run this step again.")
        print(f"     That reads the richest {suggested:,} rows, balanced across speaker")
        print("     types, instead of everything. This is the option to take.")
        print("\n  2. Narrow the corpus: fewer subreddits on the Subreddits tab,")
        print("     or a shorter time window in the market file.")
        print("\n  This limit cannot be raised from the page, and the automatic")
        print("  no-pasting path needs an API key and the command line. Both are")
        print("  deliberate: this many pastes is the drudgery the system exists to")
        print("  remove.")
    else:
        print(f"\n  1. Read a sample instead (recommended):")
        print(f"       {PY} scripts/{stage}.py {market} --top={suggested}")
        print(f"     The richest {suggested:,} rows, balanced across speaker types.")
        print("\n  2. Run it automatically, no pasting:")
        print(f"       set ANTHROPIC_API_KEY=...   then   {PY} scripts/{stage}.py "
              f"{market} --api")
        # Plain ASCII: this module has no stdout.reconfigure of its own, so an em-dash
        # renders as a replacement character on a cp1252 console.
        print("\n  3. Narrow the corpus - fewer subreddits, or a shorter window.")
        print(f"\nIf you genuinely want {n} pastes, pass --force.")
    print("!" * 60)
    sys.exit(1)


def write_paste_batches(stage, prompt_template, batches, to_text):
    """Write prompts/batches/<stage>-NN.txt plus a README telling the user what to do."""
    from _common import workspace
    d = workspace() / "prompts" / "batches"
    d.mkdir(parents=True, exist_ok=True)
    for old in d.glob(f"{stage}-*.txt"):
        old.unlink()

    paths = []
    for i, batch in enumerate(batches, 1):
        body = "\n".join(to_text(r) for r in batch)
        text = prompt_template.replace("{{BATCH}}", body).replace(
            "{{N}}", str(i)).replace("{{TOTAL}}", str(len(batches)))
        p = d / f"{stage}-{i:02d}.txt"
        p.write_text(text, encoding="utf-8")
        paths.append(p)

    (d / f"{stage}-HOW-TO.txt").write_text(
        f"""{stage.upper()} -- {len(batches)} batches to paste

For each file {stage}-01.txt .. {stage}-{len(batches):02d}.txt:

  1. Open it and copy everything.
  2. Paste into Claude or ChatGPT.
  3. The reply is JSON. Copy the JSON only.
  4. Save it as  replies/{stage}-01.json  (matching the batch number).

When all {len(batches)} are saved, run the next script. It reads the replies folder.

If a reply is cut off, ask "continue" and append the rest. The scripts validate every
row against the batch it came from, so a truncated or mismatched reply is reported
rather than silently dropped.
""", encoding="utf-8")
    return d, paths


def locate(missing, batches, stage):
    """Which batch files hold the missing ids, as a ready-to-read summary.

    The shortfall check used to print six ids and stop. Correct, but not actionable:
    an operator holding 12 batch files cannot tell which one to paste again from a bare
    comment id, and the recovery instruction ("re-run the batches holding them") does not
    say which those are. Naming the file turns a true statement into an instruction.
    """
    want = set(missing)
    hits = []
    for i, batch in enumerate(batches, 1):
        n = sum(1 for r in batch if r.get("comment_id") in want)
        if n:
            hits.append(f"{stage}-{i:02d} ({n} row{'s' if n != 1 else ''})")
    return hits


def repair_inner_quotes(text):
    """Escape double quotes that appear INSIDE a JSON string value.

    The single most likely way a reply fails to parse, and it is caused by the job
    itself: this stage extracts VERBATIM text, and Reddit is full of quoted words --
    "pineapple" updo, so-called "late bloomer". A model that copies the quote faithfully
    produces invalid JSON, and the whole batch of 50 rows is rejected for it. Punishing a
    correct extraction with total loss is the wrong trade.

    Deliberately narrow. It walks the text tracking whether it is inside a string, and
    escapes only a quote that is NOT followed by a structural character (, : } ] or end).
    A quote that legitimately closes a value is always followed by one of those, possibly
    after whitespace. Anything it cannot resolve it leaves alone, and the caller only
    accepts the result if it then parses -- so a wrong guess fails loudly rather than
    silently changing someone's data.
    """
    out, in_str, esc = [], False, False
    for i, ch in enumerate(text):
        if esc:
            out.append(ch); esc = False; continue
        if ch == "\\":
            out.append(ch); esc = True; continue
        if ch == '"':
            if not in_str:
                in_str = True; out.append(ch); continue
            nxt = ""
            for c in text[i + 1:]:
                if not c.isspace():
                    nxt = c
                    break
            if nxt in (",", ":", "}", "]", ""):
                in_str = False; out.append(ch)
            else:
                out.append('\\"')          # inside a value -> escape it
            continue
        out.append(ch)
    return "".join(out)


def read_paste_replies(stage):
    """Read prompts/batches/replies/<stage>-NN.json back in."""
    from _common import workspace
    d = workspace() / "prompts" / "batches" / "replies"
    if not d.exists():
        return None
    rows = []
    for p in sorted(d.glob(f"{stage}-*.json")):
        try:
            # utf-8-SIG, not utf-8. Notepad -- the default editor for a .json on
            # Windows, and what the HOW-TO effectively tells the operator to use --
            # writes a byte-order mark, and json.loads rejects it outright. Found by a
            # real end-to-end run: the reply was perfect, 150 valid rows, and the whole
            # batch was skipped with "not valid JSON". utf-8-sig reads both.
            data = json.loads(p.read_text(encoding="utf-8-sig"))
        except json.JSONDecodeError as e:
            raw = p.read_text(encoding="utf-8-sig")
            try:
                data = json.loads(repair_inner_quotes(raw))
            except json.JSONDecodeError:
                # Show WHERE. The operator is holding a 48 KB file and "Expecting ','
                # at line 1 column 20141" is not something a person can act on.
                line = raw.splitlines()[e.lineno - 1] if e.lineno <= len(
                    raw.splitlines()) else ""
                lo = max(0, e.colno - 60)
                print(f"  {p.name}: not valid JSON -- {e.msg} at line {e.lineno}, "
                      f"column {e.colno}")
                print(f"      ...{line[lo:e.colno + 60]}...")
                print(f"      {' ' * min(63, e.colno - lo + 3)}^ here")
                print("      Most often a double quote inside a quote that was not")
                print('      escaped as \\". Fix that character and re-run --collect.')
                continue
            print(f"  {p.name}: REPAIRED -- unescaped quote(s) inside a value. The "
                  f"reply was valid apart from that.")
        if isinstance(data, dict):
            data = data.get("results") or data.get("rows") or []
        rows.extend(data)
        print(f"  {p.name}: {len(data)} rows")
    return rows


def call_api(prompt, max_tokens=32000, retries=3):
    """One Messages API call. Returns text, or None.

    max_tokens must scale with BATCH_CHARS. When batches were raised to 180k chars the
    old 8000-token default became too small for the reply: a relevance batch of ~250
    comments needs one JSON object each, and a truncated array is unparseable, so the
    whole batch would silently return zero rows.
    """
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        print("ANTHROPIC_API_KEY is not set. Use the paste path, or set the key.")
        sys.exit(1)
    payload = json.dumps({
        "model": MODEL,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": prompt}],
    }).encode("utf-8")
    req = urllib.request.Request(API_URL, data=payload, headers={
        "content-type": "application/json",
        "x-api-key": key,
        "anthropic-version": "2023-06-01",
    })
    import time
    delay = 4.0
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                data = json.loads(r.read().decode("utf-8"))
            return "".join(b.get("text", "") for b in data.get("content", []))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:200]
            print(f"    [API {e.code}] {body}")
            if e.code in (429, 500, 502, 503, 529) and attempt < retries - 1:
                time.sleep(delay)
                delay *= 2
                continue
            return None
        except Exception as e:
            print(f"    [{type(e).__name__}] retrying")
            if attempt < retries - 1:
                time.sleep(delay)
                delay *= 2
                continue
            return None
    return None


def parse_json_rows(text):
    """Pull a JSON array out of a model reply, tolerating prose and code fences."""
    if not text:
        return []
    t = text.strip()
    if "```" in t:
        parts = t.split("```")
        for p in parts:
            p = p.strip()
            if p.startswith("json"):
                p = p[4:].strip()
            if p.startswith("[") or p.startswith("{"):
                t = p
                break
    start = min([i for i in (t.find("["), t.find("{")) if i != -1], default=-1)
    if start == -1:
        return []
    end = max(t.rfind("]"), t.rfind("}"))
    try:
        data = json.loads(t[start:end + 1])
    except json.JSONDecodeError:
        return []
    if isinstance(data, dict):
        data = data.get("results") or data.get("rows") or []
    return data if isinstance(data, list) else []
