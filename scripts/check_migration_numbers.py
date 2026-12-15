"""Warn when this branch adds a migration whose number main has also used since the branch point.

Fetches main first, but only when this branch adds migrations, so most commits stay offline and fast.
"""

from pathlib import PurePosixPath
import subprocess
import sys

BASE = "origin/main"
MIGRATIONS = ":(glob)**/migrations/[0-9][0-9][0-9][0-9]_*.py"


def git(*args):
    result = subprocess.run(["git", *args], capture_output=True, text=True)
    return result.stdout.split() if result.returncode == 0 else None


def added_migrations(*diff_args):
    """Map (migrations dir, number) to each migration file added in the given diff."""
    paths = git("diff", "--name-only", "--diff-filter=A", *diff_args, "--", MIGRATIONS)
    return {(str(PurePosixPath(p).parent), PurePosixPath(p).name[:4]): p for p in paths}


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

    clashes = sorted(
        (ours[k], theirs[k])
        for k in ours.keys() & theirs.keys()
        if ours[k] != theirs[k]
    )
    if clashes:
        print(
            f"WARNING: migration numbers also used on {BASE}. Merge it, then renumber or add a merge migration:"
        )
        for mine, other in clashes:
            print(f"  {mine}  vs  {other}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
