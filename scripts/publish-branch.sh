#!/usr/bin/env bash
# Publishes a folder as the only commit of a branch, replacing the branch's history. Keeps large
# study inputs (the backtest-data branch) out of main. Usage: scripts/publish-branch.sh FOLDER BRANCH
# Needs GH_TOKEN and GITHUB_REPOSITORY (set in GitHub Actions).
set -euo pipefail
folder="$1"
branch="$2"
cd "$folder"
git init -q -b "$branch"
git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git add -A
git commit -q -m "Backtest inputs $(date -u +%F)"
git push -q -f "https://x-access-token:${GH_TOKEN}@github.com/${GITHUB_REPOSITORY}.git" "HEAD:refs/heads/${branch}"
du -sh . | sed 's/^/Published size: /'
