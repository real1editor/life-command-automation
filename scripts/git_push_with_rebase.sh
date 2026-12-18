#!/usr/bin/env bash
set -euo pipefail

# Usage: git_push_with_rebase.sh <remote> <branch> <max_attempts>
remote="${1:-origin}"
branch="${2:-${GITHUB_REF_NAME:-main}}"
max_attempts="${3:-4}"

for attempt in $(seq 1 "$max_attempts"); do
  echo "[git-push] attempt ${attempt}/${max_attempts}: fetch+rebase ${remote}/${branch}"
  git fetch "$remote" "$branch"
  if ! git rebase "${remote}/${branch}"; then
    echo "[git-push] rebase failed; aborting rebase" >&2
    git rebase --abort || true
    if [ "$attempt" -eq "$max_attempts" ]; then
      exit 1
    fi
    sleep $((attempt * 2))
    continue
  fi

  if git push "$remote" "HEAD:${branch}"; then
    echo "[git-push] push succeeded"
    exit 0
  fi

  echo "[git-push] push rejected; retrying" >&2
  if [ "$attempt" -eq "$max_attempts" ]; then
    exit 1
  fi
  sleep $((attempt * 2))
done

exit 1
