#!/usr/bin/env bash
set -euo pipefail

# Usage: git_push_with_rebase.sh <remote> <branch> <max_attempts>
# Bounded pull --rebase + push loop with exponential-ish backoff so parallel
# cron runs do not fail on non-fast-forward push races.
remote="${1:-origin}"
branch="${2:-${GITHUB_REF_NAME:-main}}"
max_attempts="${3:-3}"

# Shared state files that concurrent automation runs rewrite independently.
# Conflicts on these are expected; resolve them deterministically instead of
# failing the whole workflow run.
state_files=(
  "data/.telegram_channel_cursor.json"
  "data/content-queue.csv"
  "data/.telegram_state.json"
)

is_state_file() {
  local candidate="$1"
  local file
  for file in "${state_files[@]}"; do
    if [ "$candidate" = "$file" ]; then
      return 0
    fi
  done
  return 1
}

only_state_conflicts() {
  local files=("$@")
  local file
  if [ "${#files[@]}" -eq 0 ]; then
    return 1
  fi
  for file in "${files[@]}"; do
    if ! is_state_file "$file"; then
      return 1
    fi
  done
  return 0
}

resolve_state_conflicts() {
  local file
  for file in "$@"; do
    # Deterministically keep the remote version of shared state files.
    if git cat-file -e "MERGE_HEAD:${file}" 2>/dev/null; then
      git checkout --theirs -- "$file"
      git add -- "$file"
    else
      # Remote removed the file; accept that removal deterministically.
      git rm -f --ignore-unmatch -- "$file" >/dev/null 2>&1 || true
    fi
  done
}

for attempt in $(seq 1 "$max_attempts"); do
  echo "[git-push] attempt ${attempt}/${max_attempts}: pull --rebase ${remote}/${branch}"
  if git pull --rebase "$remote" "$branch"; then
    if git push "$remote" "HEAD:${branch}"; then
      echo "[git-push] push succeeded"
      exit 0
    fi

    echo "[git-push] push rejected; retrying" >&2
    if [ "$attempt" -eq "$max_attempts" ]; then
      exit 1
    fi
    sleep $((attempt * 2))
    continue
  fi

  mapfile -t rebase_conflicts < <(git diff --name-only --diff-filter=U)
  echo "[git-push] rebase failed; conflicted paths: ${rebase_conflicts[*]:-<none>}" >&2
  git rebase --abort || true

  if only_state_conflicts "${rebase_conflicts[@]}"; then
    echo "[git-push] shared state conflict; merging ${remote}/${branch} with deterministic resolution"
    git fetch "$remote" "$branch" || true
    merged=0
    if git merge --no-edit "${remote}/${branch}"; then
      merged=1
    else
      mapfile -t merge_conflicts < <(git diff --name-only --diff-filter=U)
      if only_state_conflicts "${merge_conflicts[@]}"; then
        resolve_state_conflicts "${merge_conflicts[@]}"
        if git commit --no-edit; then
          merged=1
        else
          echo "[git-push] failed to commit state resolution; aborting merge" >&2
          git merge --abort || true
        fi
      else
        echo "[git-push] non-state merge conflict; aborting merge" >&2
        git merge --abort || true
      fi
    fi

    if [ "$merged" -eq 1 ]; then
      if git push "$remote" "HEAD:${branch}"; then
        echo "[git-push] push succeeded after state conflict resolution"
        exit 0
      fi
      echo "[git-push] push rejected after merge; retrying" >&2
      if [ "$attempt" -eq "$max_attempts" ]; then
        exit 1
      fi
      sleep $((attempt * 2))
      continue
    fi
  fi

  echo "[git-push] non-state or unresolvable conflict; retrying" >&2
  if [ "$attempt" -eq "$max_attempts" ]; then
    exit 1
  fi
  sleep $((attempt * 2))
done

exit 1
