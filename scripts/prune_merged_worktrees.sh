#!/usr/bin/env bash
# Remove git worktrees (and their local branches) whose GitHub PRs have been
# merged.
#
# A worktree is removed only if ALL of these hold:
#   - its branch has a merged PR (checked with `gh`)
#   - it has no uncommitted changes or untracked files
#   - every local commit on the branch is contained in the merged PR
# Anything else is skipped with a reason. The main worktree and the worktree
# you are currently in are never touched.
#
# Requirements: git, gh (authenticated), run from inside the repo.
#
# Usage:
#   bash scripts/prune_merged_worktrees.sh       remove eligible worktrees
#   bash scripts/prune_merged_worktrees.sh -n    dry run: only report what would be removed
#
# As a post-merge hook (runs after every `git pull` / `git merge`), run this
# once from the main worktree. Hooks are shared by all worktrees of a repo, and
# the main worktree's copy is the one that never gets pruned.
#   ln -s "$PWD/scripts/prune_merged_worktrees.sh" "$(git rev-parse --git-common-dir)/hooks/post-merge"

set -uo pipefail

prune() {
  dry=
  [ "${1:-}" = -n ] && dry=1

  main_path=$(git worktree list --porcelain | awk '/^worktree/{print substr($0, 10); exit}')
  current_path=$(git rev-parse --show-toplevel)

  git fetch -q --prune

  git worktree list --porcelain |
    awk '/^worktree/{p=substr($0, 10)} /^branch/{sub("refs/heads/", "", $2); print $2 "\t" p}' |
    while IFS=$'\t' read -r branch path; do
      [ "$path" = "$main_path" ] && continue

      head=$(gh pr list --head "$branch" --state merged --json headRefOid --jq '.[0].headRefOid // empty')
      [ -z "$head" ] && continue

      if [ "$path" = "$current_path" ]; then
        echo "skip $branch: it is the current worktree"
        continue
      fi
      if [ -n "$(git -C "$path" status --porcelain)" ]; then
        echo "skip $branch: uncommitted or untracked files"
        continue
      fi
      # The PR head may no longer exist on any branch after a squash merge,
      # so fetch it by SHA to be able to compare against it.
      git cat-file -e "$head" 2>/dev/null || git fetch -q origin "$head" 2>/dev/null
      if ! git merge-base --is-ancestor "$(git -C "$path" rev-parse HEAD)" "$head" 2>/dev/null; then
        echo "skip $branch: has commits that are not in the merged PR"
        continue
      fi

      if [ -n "$dry" ]; then
        echo "would remove $branch ($path)"
      else
        git worktree remove "$path" && git branch -D -q "$branch" && echo "removed $branch"
      fi
    done
}

prune "$@" 2>&1 | sed 's/^/[prune_merged_worktrees.sh] /'
