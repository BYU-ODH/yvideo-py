"""Warn when this branch and main have both added migrations to the same app since the branch point.

Either side's new migration becomes a leaf node, so Django will see conflicting migrations once they meet.
Fetches main first, but only when this branch adds migrations, so most commits stay offline and fast.
"""

from collections import defaultdict
from pathlib import PurePosixPath
import subprocess
import sys

BASE = "origin/main"
MIGRATIONS = ":(glob)**/migrations/[0-9][0-9][0-9][0-9]_*.py"


def git(*args):
    result = subprocess.run(["git", *args], capture_output=True, text=True)
    return result.stdout.split() if result.returncode == 0 else None


def added_migrations(*diff_args):
    return set(
        git("diff", "--name-only", "--diff-filter=A", *diff_args, "--", MIGRATIONS)
        or []
    )


def by_dir(paths):
    grouped = defaultdict(list)
    for p in sorted(paths):
        grouped[str(PurePosixPath(p).parent)].append(p)
    return grouped


def fetch_main():
    # A commit hook must never stop to ask for credentials or wait on a dead network.
    # Without a terminal, ssh and git fail instead of prompting for a passphrase or password.
    try:
        result = subprocess.run(
            ["git", "fetch", "-q", "origin", "main"],
            capture_output=True,
            start_new_session=True,
            timeout=10,
        )
        return result.returncode == 0
    except subprocess.TimeoutExpired:
        return False


def main():
    merge_base = git("merge-base", "HEAD", BASE)
    if not merge_base:
        return 0
    # The index holds both committed and staged work on this branch.
    ours = added_migrations("--cached", merge_base[0])
    if not ours:
        return 0
    if not fetch_main():
        print(f"Could not fetch main; comparing against a possibly stale {BASE}.")
    theirs = added_migrations(merge_base[0], BASE)
    # Mid-merge, the index already holds main's migrations, which aren't ours.
    ours = by_dir(ours - theirs)
    theirs = by_dir(theirs)

    clashes = sorted(ours.keys() & theirs.keys())
    if clashes:
        print(
            f"WARNING: these apps also have new migrations on {BASE}. Merge it, then renumber or add a merge migration:"
        )
        for d in clashes:
            print(f"  {d}")
            print(f"    this branch: {', '.join(ours[d])}")
            print(f"    {BASE}: {', '.join(theirs[d])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
