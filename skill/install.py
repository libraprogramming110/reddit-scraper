"""Install this pipeline as an agent skill, or check that the install is current.

    python skill/install.py            # install / refresh
    python skill/install.py --check    # exit non-zero if the install has drifted
    python skill/install.py --where    # just print the destination

(Windows: `py`. macOS / Linux: `python3`.)

WHY THIS IS A SCRIPT AND NOT A COPY-PASTE

The same reason scripts/package.py is a script. delivery/ was assembled by hand once, and
by the time anyone looked again it held a snapshot of every script from BEFORE the session
that fixed them -- including the version of extract.py that pasted `r/<subreddit>` in front
of every comment. The deliverable was not merely out of date: it shipped the DEFECT, wrapped
as the runnable system, while the folder next to it held the fix. Nothing errored, because
nothing was checking.

An installed skill is a third copy of those same files, sitting somewhere nobody looks,
invoked by an agent that will trust whatever it finds. It is the copy MOST likely to go
stale and the LEAST likely to be noticed, so it gets the same treatment: a script to make
it, and a --check that fails loudly.

Run --check whenever the scripts change.
"""

import filecmp
import os
import shutil
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
NAME = "reddit-avatars"
PY = "py" if sys.platform == "win32" else "python3"


def dest():
    """Where skills live. CLAUDE_SKILLS_DIR overrides, for a non-standard install."""
    override = os.environ.get("CLAUDE_SKILLS_DIR")
    base = Path(override) if override else Path.home() / ".claude" / "skills"
    return base / NAME


# (source relative to task-3, destination relative to the skill folder).
# SKILL.md sits at the skill root because that is where the agent runtime looks for it;
# everything the pipeline needs sits under system/, which is also the working directory
# every command in SKILL.md is written relative to.
FILES = [
    ("skill/SKILL.md", "SKILL.md"),
    ("scripts", "system/scripts"),
    ("prompts", "system/prompts"),
    ("markets", "system/markets"),
    ("run.py", "system/run.py"),
    ("ui.py", "system/ui.py"),
    ("ui.html", "system/ui.html"),
    ("USAGE.md", "system/USAGE.md"),
    ("README.md", "system/README.md"),
]

# batches/ and replies/ are RUN OUTPUT, not part of the tool. Installing one market's
# answered batches into the skill would hand the next market a folder of someone else's
# replies, which --collect would happily read.
SKIP_DIRS = {"__pycache__", "batches", "replies"}

# Dropped into system/ so the scripts can tell they are an installed copy and refuse
# to write a run into themselves. It is the installer's job to place it, because the
# installer is the only thing that knows a copy was made.
MARKER = "system/.installed-copy"


def pairs():
    for src, dst in FILES:
        yield ROOT / src, dest() / dst


def walk(d):
    for f in sorted(d.rglob("*")):
        if f.is_dir() or f.suffix == ".pyc" or any(p in SKIP_DIRS for p in f.parts):
            continue
        yield f


def differences():
    out = []
    for src, dst in pairs():
        if not src.exists():
            out.append(("source missing", src))
            continue
        if not dst.exists():
            out.append(("not installed", dst))
            continue
        if src.is_dir():
            for f in walk(src):
                mirror = dst / f.relative_to(src)
                if not mirror.exists():
                    out.append(("not installed", mirror))
                elif not filecmp.cmp(f, mirror, shallow=False):
                    out.append(("STALE", mirror))
        elif not filecmp.cmp(src, dst, shallow=False):
            out.append(("STALE", dst))
    return out


def expected():
    keep = {dest() / MARKER}
    for src, dst in pairs():
        if src.is_dir():
            keep.update(dst / f.relative_to(src) for f in walk(src))
        else:
            keep.add(dst)
    return keep


def extras():
    """Files in the installed skill that nothing put there.

    Almost always a run that was executed from inside the skill folder because
    AVATAR_WORKSPACE was not set -- which is exactly how 292 MB of scrape output ended
    up inside a deliverable. Catching it here is the difference between noticing and
    shipping it.
    """
    if not dest().exists():
        return []
    keep = expected()
    return [f for f in walk(dest()) if f not in keep]


def sibling_drift():
    """Warn when the deliverable's copy of SKILL.md has fallen behind this one.

    THE THIRD TIME THIS BIT.

    SKILL.md is authored here, but scripts/package.py builds delivery/ from
    task-3/skill/. Editing one and rebuilding the other ships a stale document that
    nothing flags, because task-3/skill/ and delivery/system/skill/ agree with EACH
    OTHER perfectly -- they are just both behind a third copy neither knows about.
    Same shape as the config/subs.txt trap and the stale market-config diff: two files
    agreeing while a third holds the truth.

    Detected by comparing, not remembered by discipline. Discipline failed three times.
    """
    mine = ROOT / "skill" / "SKILL.md"
    theirs = ROOT.parent / "task-3" / "skill" / "SKILL.md"   # absent in a clone
    if not theirs.exists() or not mine.exists():
        return None
    if filecmp.cmp(mine, theirs, shallow=False):
        return None
    return theirs


def main():
    args = sys.argv[1:]

    if "--where" in args:
        print(dest())
        return

    if "--check" in args:
        if not dest().exists():
            sys.exit(f"not installed at {dest()}\n\nInstall it:  py skill/install.py")
        diff, stray = differences(), extras()
        if not diff and not stray:
            files = list(walk(dest()))
            size = sum(f.stat().st_size for f in files)
            print(f"installed skill is current with the live tree.\n{dest()}")
            print(f"{len(files)} files, {size/1024:.0f} KB, nothing unexpected.")
            drift = sibling_drift()
            if drift:
                print(f"\nBUT the deliverable's copy is STALE:\n  {drift}")
                print("  package.py builds delivery/ from THAT file, not this one, so")
                print("  a rebuild would ship an out-of-date SKILL.md. Copy it across")
                print("  before rebuilding.")
                sys.exit(1)
            return
        if diff:
            print(f"installed skill is STALE -- {len(diff)} file(s) differ:\n")
            for why, p in diff[:40]:
                print(f"  {why:<16} {p}")
            if len(diff) > 40:
                print(f"  ... and {len(diff) - 40} more")
            print("\nRefresh it:  py skill/install.py")
        if stray:
            size = sum(f.stat().st_size for f in stray)
            print(f"\nthe installed skill holds {len(stray)} file(s) nothing put there "
                  f"({size/1024:.0f} KB):\n")
            for f in stray[:20]:
                print(f"  UNEXPECTED       {f}")
            if len(stray) > 20:
                print(f"  ... and {len(stray) - 20} more")
            print("\nAlmost certainly a run made with AVATAR_WORKSPACE unset, so its output")
            print("was written into the tool. Delete them and set the variable.")
        sys.exit(1)

    n = 0
    for src, dst in pairs():
        if not src.exists():
            print(f"  SKIP (missing) {src.relative_to(ROOT)}")
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(src, dst,
                            ignore=shutil.ignore_patterns(*SKIP_DIRS, "*.pyc"))
        else:
            shutil.copy2(src, dst)
        n += 1

    (dest() / MARKER).write_text(
        "Written by skill/install.py. Do not delete.\n"
        "Its presence tells the scripts they are an installed copy, so they refuse\n"
        "to write run output into this folder unless AVATAR_WORKSPACE says where\n"
        "it should go.\n",
        encoding="utf-8")

    files = list(walk(dest()))
    size = sum(f.stat().st_size for f in files)
    print(f"installed '{NAME}' from {n} source path(s)")
    print(f"  {dest()}")
    print(f"  {len(files)} files, {size/1024:.0f} KB")
    print(f"\nverify with:  py skill/install.py --check")


if __name__ == "__main__":
    main()
