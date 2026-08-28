"""A minimal local interface for the Reddit -> avatars pipeline.

    py ui.py            then open the browser window it opens for you

WHAT THIS IS, AND WHAT IT DELIBERATELY IS NOT

It is a lens over the files the command-line scripts already read and write. Every screen
reads `markets/*.json`, `out/<market>/subs.txt`, the CSVs and the avatar markdown -- the
same files, in the same places. Nothing here is a source of truth.

That constraint is what keeps it small, and it is worth stating plainly:
  * delete this file and `py run.py the height market` still works exactly as before;
  * edit subs.txt in a text editor and this page reflects it on reload;
  * a run started here is an ordinary detached process writing an ordinary log, so
    closing the browser cannot kill a two-hour fetch, and reopening it reattaches.

Stack is Python's standard library and one HTML page. No Flask, no npm, no build step, no
database, no accounts. One person, their own laptop, occasional use -- anything more would
be machinery nobody asked for, and it would change the install instructions from "have
Python" to something longer.
"""

import http.server
import io
import json
import mimetypes
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
import zipfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "scripts"))
import _common as C  # noqa: E402  -- needs the path above
PORT = int(os.environ.get("PORT", 8765))

# stage -> (script, extra args, log filename). The log names match what the CLI already
# writes, so a run started here and a run started in a terminal are indistinguishable.
STAGES = {
    "map":       ("discover.py", ["--map"], "discover-map.log"),
    "discover":  ("discover.py", [], "discover.log"),
    "fetch":     ("fetch.py", [], "fetch.log"),
    "report":    ("report.py", [], "report.log"),
    "relevance": ("relevance.py", [], "relevance.log"),
    "extract":   ("extract.py", [], "extract.log"),
    # No parameters: avatars.py resolves min cluster size from the extract and
    # prints what it chose. The UI passing --min=5 --max-avatars=9 while the CLI
    # defaulted to 25/8 meant the same button and the same command produced
    # different avatars, and neither said so.
    "avatars":   ("avatars.py", [], "avatars.log"),
    # Reading the pasted replies back in. These had no button, so a run started in the
    # browser could not be finished in the browser: you pasted every answer, pressed
    # "Build avatars" and got nothing, with nothing on screen saying why. The names match
    # the keys the scripts already record in run-manifest.json (see shortfall() below),
    # so a collect run started here and one started in a terminal are the same event.
    # No --top is passed on purpose -- both scripts recover it from the manifest, which
    # is the value the batches were actually written with.
    "relevance-collect": ("relevance.py", ["--collect"], "relevance-collect.log"),
    "extract-collect":   ("extract.py", ["--collect"], "extract-collect.log"),
}

_running = {}   # (market, stage) -> Popen


# Both of these were duplicated here, computed from ui.py's own ROOT. That is two
# definitions of where a run lives, and the UI's copy could not see AVATAR_WORKSPACE
# at all -- so under a skill install the page would have shown an empty market list
# while the CLI ran fine. One definition, in _common.
def markets():
    return sorted({p.stem for d in (C.workspace() / "markets", C.MARKETS)
                   for p in d.glob("*.json")})


def out_dir(market):
    return C.workspace() / "out" / market


def read_subs(market):
    """Parse subs.txt into the three sections the pipeline understands."""
    p = out_dir(market) / "subs.txt"
    if not p.exists():
        return None
    out, section = {"wholesale": [], "keyword": [], "rejected": []}, None
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        m = re.fullmatch(r"\[(\w+)\]", line)
        if m:
            section = m.group(1) if m.group(1) in out else None
            continue
        if not section or not line:
            continue
        if line.startswith("#"):
            body = line.lstrip("# ").strip()
            if not body or body.startswith("---"):
                continue
            # subs.txt carries explanatory prose in the [rejected] block as well as
            # candidates. Without this, sentences like "# Scoring is deliberately
            # imperfect: ..." were parsed as a subreddit called r/Scoring, and the UI
            # offered them as things to tick.
            #
            # A real candidate line is written by discover.py as:
            #     # <name>   <n> subs   <description>
            # so require the subscriber count to be there. Prose never has it.
            m2 = re.match(r"([A-Za-z0-9_]{2,21})\s+([\d,]+)\s+subs\s*(.*)$", body)
            if not m2:
                continue
            desc = " ".join(m2.group(3).split())[:64]
            out["rejected"].append({
                "name": m2.group(1),
                "members": m2.group(2),
                "note": desc})
        else:
            out[section].append({"name": line.split()[0], "note": ""})
    return out


def write_subs(market, data):
    """Write subs.txt back. Format is exactly what discover.py parses."""
    p = out_dir(market) / "subs.txt"
    lines = [
        "# Subreddit map for market: " + market,
        "# Edited via the UI. The command line reads this same file.",
        "#",
        "# [wholesale] every post in the subreddit is pulled",
        "# [keyword]   only posts matching thread_terms are pulled",
        "# [rejected]  ignored, kept so the decision stays visible",
        "", "[wholesale]",
    ]
    lines += [s for s in data.get("wholesale", [])]
    lines += ["", "[keyword]"]
    lines += [s for s in data.get("keyword", [])]
    lines += ["", "[rejected]"]
    lines += ["# " + s for s in data.get("rejected", [])]
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")


def status(market):
    o = out_dir(market)
    def n_rows(name):
        f = o / name
        if not f.exists():
            return 0
        with open(f, encoding="utf-8-sig") as fh:
            return max(0, sum(1 for _ in fh) - 1)
    return {
        "subs":      (o / "subs.txt").exists(),
        "threads":   (o / "threads.jsonl").exists(),
        "comments":  any(o.glob("comments*.jsonl")),
        "relevant":  n_rows("relevant.csv"),
        "relevant2": n_rows("relevant2.csv"),
        "extracted": n_rows("extracted.csv"),
        "quotes":    n_rows("quotes.csv"),
        "avatars":   len(list((o / "avatars").glob("*.md"))) if (o / "avatars").exists() else 0,
        "running":   [k[1] for k, v in _running.items()
                      if k[0] == market and v.poll() is None],
        # A stage that returned 72% of its rows is not a stage that succeeded. extract.py
        # has always printed "no result for 63", and the page showed nothing at all -- so
        # the number was walked past and then written into the deliverable as a deliberate
        # cap. Surfaced here as a status row, next to the counts it silently invalidates.
        "shortfall": shortfall(market),
    }


def shortfall(market):
    """Rows the extract stage asked about and never got an answer for."""
    man = out_dir(market) / "run-manifest.json"
    if not man.exists():
        return 0
    try:
        stages = json.loads(man.read_text(encoding="utf-8")).get("stages") or {}
    except (json.JSONDecodeError, OSError):
        return 0
    return int((stages.get("extract-collect") or {}).get("no_result") or 0)


def start_stage(market, stage, force=False, top=None):
    script, args, logname = STAGES[stage]
    if force:
        # discover.py --map refuses to overwrite subs.txt without --force, because that
        # file holds human curation. The page asks for confirmation first, so the intent
        # is explicit rather than a stray click.
        args = args + ["--force"]
    # The sample size existed only in the CLI. Clicking the AI steps on this page
    # therefore batched the ENTIRE corpus -- 13,912 comments, 26 relevance pastes and 24
    # extract pastes, against a stated 12-per-stage target -- while the same stage run
    # from a terminal with --top=600 produced 4 and 3. Same button, same script, wildly
    # different work, and the page said nothing about it.
    if top and stage in ("relevance", "extract"):
        args = args + [f"--top={int(top)}"]
    key = (market, stage)
    if key in _running and _running[key].poll() is None:
        return {"ok": False, "error": "already running"}
    out_dir(market).mkdir(parents=True, exist_ok=True)
    log = out_dir(market) / logname
    fh = open(log, "w", encoding="utf-8")
    # Detached: the run outlives this page, and the browser closing cannot kill it.
    _running[key] = subprocess.Popen(
        [sys.executable, "-u", str(ROOT / "scripts" / script), market] + args,
        stdout=fh, stderr=subprocess.STDOUT, cwd=str(ROOT))
    return {"ok": True, "log": logname}


def tail_log(market, stage, n=60):
    _, _, logname = STAGES.get(stage, (None, None, None))
    if not logname:
        return {"lines": [], "running": False}
    p = out_dir(market) / logname
    lines = []
    if p.exists():
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()[-n:]
    key = (market, stage)
    return {"lines": lines,
            "running": key in _running and _running[key].poll() is None}


def avatars(market):
    d = out_dir(market) / "avatars"
    if not d.exists():
        return []
    out = []
    for f in sorted(d.glob("*.md")):
        out.append({"name": f.stem, "text": f.read_text(encoding="utf-8")})
    return out


def corpus(market, source="relevant", q="", speaker="", tier="", limit=200):
    import csv as _csv
    p = out_dir(market) / f"{source}.csv"
    if not p.exists():
        return {"rows": [], "total": 0, "matched": 0}
    rows, matched = [], 0
    ql = q.lower()
    with open(p, encoding="utf-8-sig") as f:
        for r in _csv.DictReader(f):
            body = r.get("body") or r.get("quote") or r.get("verbatim") or ""
            spk = r.get("speaker_llm") or r.get("speaker") or ""
            if q and ql not in body.lower():
                continue
            if speaker and spk != speaker:
                continue
            if tier and (r.get("tier") or "") != tier:
                continue
            matched += 1
            if len(rows) < limit:
                rows.append({"body": body[:900], "subreddit": r.get("subreddit", ""),
                             "speaker": spk, "date": r.get("date", ""),
                             "permalink": r.get("permalink", "")})
    return {"rows": rows, "matched": matched, "limit": limit}


def batches(stage):
    d = ROOT / "prompts" / "batches"
    if not d.exists():
        return []
    out = []
    for f in sorted(d.glob(f"{stage}-[0-9]*.txt")):
        reply = d / "replies" / f"{f.stem}.json"
        out.append({"name": f.stem, "chars": f.stat().st_size,
                    "text": f.read_text(encoding="utf-8"),
                    "done": reply.exists()})
    return out


def zip_batches(stage):
    """All of one stage's batch files as a single zip, in memory.

    One download per round rather than one per batch: at extract size that is 12 files,
    and a browser will not hand over twelve downloads without a fight. The HOW-TO goes in
    with them, because a folder of numbered .txt files with no instructions is exactly the
    kind of thing that gets opened once and abandoned.
    """
    bs = batches(stage)
    if not bs:
        return None
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for b in bs:
            z.writestr(b["name"] + ".txt", b["text"])
        howto = ROOT / "prompts" / "batches" / f"{stage}-HOW-TO.txt"
        if howto.exists():
            z.writestr(howto.name, howto.read_text(encoding="utf-8"))
    return buf.getvalue()


def save_uploads(stage, files, start=1, replace_all=None):
    """Save pasted replies, naming them ourselves.

    llm.read_paste_replies() globs `<stage>-*.json`, which has two teeth. A reply the
    browser saved as `chat.json` is not matched and vanishes with no error -- the run just
    comes back short. And replies left over from an earlier run are pooled in alongside the
    new ones, so ids arrive twice. Both are silent.

    So the operator does not get to choose the filename: we number them, and a FULL set
    clears the previous one first. Which file a row came from does not matter to
    correctness -- every row is checked by id against the batch it belongs to on collect --
    but whether the file is *seen at all* does.

    A PARTIAL upload tops up instead of replacing, and that is not a convenience. When
    relevance.py --collect finds rows the model never answered it stops the run and tells
    the operator to re-paste the batches holding them, because answered batches are re-read
    from disk. Wiping the whole set on every upload made that recovery impossible from the
    browser: re-pasting the one bad batch would delete the three good ones and make the
    shortfall worse. The only way out was a terminal, which is the thing this page exists
    to remove.
    """
    d = ROOT / "prompts" / "batches" / "replies"
    d.mkdir(parents=True, exist_ok=True)
    if replace_all is None:
        replace_all = len(files) >= len(batches(stage))
    if replace_all:
        for stale in d.glob(f"{stage}-*.json"):
            stale.unlink()
    results = []
    for i, text in enumerate(files, start):
        name = f"{stage}-{i:02d}"
        r = save_reply(stage, name, text)
        r["name"] = name
        results.append(r)
    saved = sum(1 for r in results if r.get("ok"))
    on_disk = len(list(d.glob(f"{stage}-*.json")))
    return {"ok": saved > 0, "saved": saved, "total": len(files),
            "on_disk": on_disk, "expected": len(batches(stage)),
            "replaced_all": replace_all, "results": results}


def save_reply(stage, name, text):
    d = ROOT / "prompts" / "batches" / "replies"
    d.mkdir(parents=True, exist_ok=True)
    t = text.strip()
    if "```" in t:
        parts = [p.strip() for p in t.split("```")]
        for p in parts:
            if p.startswith("json"):
                p = p[4:].strip()
            if p.startswith("[") or p.startswith("{"):
                t = p
                break
    start = min([i for i in (t.find("["), t.find("{")) if i != -1], default=-1)
    if start == -1:
        return {"ok": False, "error": "no JSON found in that reply"}
    end = max(t.rfind("]"), t.rfind("}"))
    try:
        data = json.loads(t[start:end + 1])
    except json.JSONDecodeError as e:
        return {"ok": False, "error": f"reply is not valid JSON: {e}"}
    (d / f"{name}.json").write_text(json.dumps(data, indent=1), encoding="utf-8")
    return {"ok": True, "rows": len(data) if isinstance(data, list) else 1}


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, obj, code=200, ctype="application/json"):
        body = (json.dumps(obj) if ctype == "application/json"
                else obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(self, data, ctype, filename):
        """Binary response. _send() hardcodes utf-8 encoding and a charset header, which
        a zip is not and does not have -- hence a second path rather than a flag on the
        first, so nothing that already works can be broken by this."""
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        qs = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        m = qs.get("market", "")
        try:
            if u.path == "/":
                return self._send(index_html(), ctype="text/html")
            if u.path == "/api/markets":
                # Ordered by how far along each market is. Opening on an alphabetically
                # first but never-run market shows an empty system, which reads as broken.
                ms = markets()
                ranked = sorted(ms, key=lambda x: -(status(x)["relevant"]
                                                    + status(x)["avatars"] * 1000))
                return self._send({"markets": ranked,
                                   "progress": {x: status(x)["relevant"] for x in ms}})
            if u.path == "/api/status":
                return self._send(status(m))
            if u.path == "/api/config":
                p = ROOT / "markets" / f"{m}.json"
                return self._send(json.loads(p.read_text(encoding="utf-8"))
                                  if p.exists() else {})
            if u.path == "/api/subs":
                subs = read_subs(m)
                if not subs:
                    return self._send({"saved": False})
                sp = out_dir(m) / "subs.txt"
                subs["saved"] = True
                subs["saved_at"] = time.strftime(
                    "%d %b %H:%M", time.localtime(sp.stat().st_mtime))
                return self._send(subs)
            if u.path == "/api/log":
                return self._send(tail_log(m, qs.get("stage", "")))
            if u.path == "/api/avatars":
                return self._send({"avatars": avatars(m)})
            if u.path == "/api/corpus":
                return self._send(corpus(m, qs.get("source", "relevant"),
                                         qs.get("q", ""), qs.get("speaker", ""),
                                         qs.get("tier", ""),
                                         int(qs.get("limit", 200))))
            if u.path == "/api/batches":
                return self._send({"batches": batches(qs.get("stage", "relevance"))})
            if u.path == "/api/download":
                stage = qs.get("stage", "relevance")
                z = zip_batches(stage)
                if not z:
                    return self._send({"error": f"no {stage} batches yet"}, 404)
                return self._send_bytes(z, "application/zip", f"{stage}-batches.zip")
        except Exception as e:
            return self._send({"error": f"{type(e).__name__}: {e}"}, 500)
        self._send({"error": "not found"}, 404)

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        n = int(self.headers.get("Content-Length", 0))
        try:
            data = json.loads(self.rfile.read(n) or b"{}")
        except json.JSONDecodeError:
            return self._send({"error": "bad json"}, 400)
        try:
            if u.path == "/api/subs":
                write_subs(data["market"], data)
                return self._send({"ok": True})
            if u.path == "/api/run":
                return self._send(start_stage(data["market"], data["stage"],
                                              bool(data.get("force")),
                                              data.get("top")))
            if u.path == "/api/upload":
                return self._send(save_uploads(data["stage"], data["files"],
                                               int(data.get("start", 1)),
                                               data.get("replace_all")))
        except Exception as e:
            return self._send({"error": f"{type(e).__name__}: {e}"}, 500)
        self._send({"error": "not found"}, 404)


def index_html():
    """Read ui.html on EVERY request. Do not cache this in a module-level constant.

    It was a constant once. The effect: editing ui.html changed the file on disk, every
    check of the file passed, and the browser kept serving the version captured at import
    until the server was restarted. That cost about an hour chasing a bug that had already
    been fixed -- the worst kind, because every piece of evidence says you are wrong.

    A dev server that does not reflect the file on disk is worse than no dev server. The
    read is a few hundred microseconds against a human clicking refresh.
    """
    p = Path(__file__).resolve().parent / "ui.html"
    if not p.exists():
        return "<h1>ui.html missing</h1>"
    return p.read_text(encoding="utf-8")


def main():
    if not (ROOT / "ui.html").exists():
        print("ui.html is missing next to ui.py — cannot start.")
        sys.exit(1)
    url = f"http://127.0.0.1:{PORT}/"
    print(f"Reddit research UI  ->  {url}")
    print("The command line still works exactly as before; this is only a lens.")
    print("Ctrl+C to stop.\n")
    threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    with http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler) as srv:
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            print("\nstopped. any run started here keeps going in the background.")


if __name__ == "__main__":
    main()
