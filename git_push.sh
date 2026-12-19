#!/usr/bin/env bash
# git_push.sh - commit your changes and push them to GitHub.
#
#   ./git_push.sh                      commit with an automatic message, then push
#   ./git_push.sh "Fix scrolling bug"  commit with your own message, then push
#   ./git_push.sh --dry-run            show what would be committed, change nothing
#
# Run it from any folder: it always works on the folder this script lives in.
# On Windows, run it from "Git Bash" (installed with Git for Windows).
#
# Needs git access to the repository: either be logged in to GitHub on this
# computer (https/credential manager) or have an SSH key registered with GitHub.

set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/beloncfy/photo_deduplicator.git}"
BRANCH="${BRANCH:-main}"
REMOTE="origin"
# Identity used only if git has none configured. This is GitHub's private "noreply"
# address, so your real email is not published.
DEFAULT_NAME="beloncfy"
DEFAULT_EMAIL="beloncfy@users.noreply.github.com"

cd "$(dirname "$0")"

say()  { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
ok()   { printf '\033[1;32m OK\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m !!\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31mERR\033[0m %s\n' "$*" >&2; exit 1; }

DRY_RUN=0
MSG=""
for arg in "$@"; do
  case "$arg" in
    -n|--dry-run) DRY_RUN=1 ;;
    -h|--help)    sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *)            MSG="$arg" ;;
  esac
done

command -v git >/dev/null 2>&1 || die "git is not installed. Get it from https://git-scm.com/downloads"

# ---- 1. make sure this folder is a git repository connected to GitHub --------------------
if [ ! -d .git ]; then
  say "This folder is not a git repository yet - setting it up"
  # The GitHub repository uses the SHA-256 object format; a local repo must match it.
  git init -q -b "$BRANCH" --object-format=sha256
  git remote add "$REMOTE" "$REPO_URL"
  git fetch -q "$REMOTE" "$BRANCH" || die "Could not reach $REPO_URL (check your internet connection and GitHub login)."
  git reset -q "$REMOTE/$BRANCH"     # adopt the existing history, keep the files as they are
  ok "Connected to $REPO_URL"
fi

if ! git remote get-url "$REMOTE" >/dev/null 2>&1; then
  git remote add "$REMOTE" "$REPO_URL"
fi
REMOTE_URL="$(git remote get-url "$REMOTE")"

git config user.name  >/dev/null 2>&1 || git config user.name  "$DEFAULT_NAME"
git config user.email >/dev/null 2>&1 || git config user.email "$DEFAULT_EMAIL"

CURRENT_BRANCH="$(git symbolic-ref --short -q HEAD || echo "")"
[ "$CURRENT_BRANCH" = "$BRANCH" ] || die "You are on branch '${CURRENT_BRANCH:-detached HEAD}', expected '$BRANCH'. Run: git checkout $BRANCH"

# ---- 2. stage changes (respecting .gitignore) and check nothing private is included ------
git add -A

# Files that must never be published. They are also listed in .gitignore; this extra step
# additionally removes one from the repository if it was pushed by mistake earlier
# (your local copy stays untouched).
NEVER_PUSH=("resume.sh")
git rm -r -q --cached --ignore-unmatch -- "${NEVER_PUSH[@]}" >/dev/null 2>&1 || true

PRIVATE_RE='(^|/)(\.env(\..*)?|id_(rsa|ed25519|ecdsa|dsa)(\.pub)?|.*\.pem|.*\.key|.*\.pfx|.*\.p12|.*\.db|.*\.db-(wal|shm)|dedup_report\.csv)$'
BAD="$(git diff --cached --name-only --diff-filter=AM | grep -E "$PRIVATE_RE" || true)"
if [ -n "$BAD" ]; then
  git reset -q
  die "These files look private and were NOT committed:
$BAD
Add them to .gitignore (or delete them) and run this script again."
fi

echo
say "Changes to be committed:"
if git diff --cached --quiet; then
  echo "    (none)"
else
  git diff --cached --stat | sed 's/^/    /'
fi
echo

if [ "$DRY_RUN" = 1 ]; then
  git reset -q
  ok "Dry run: nothing was committed or pushed."
  exit 0
fi

# ---- 3. commit ---------------------------------------------------------------------------
if git diff --cached --quiet; then
  say "No new changes to commit."
else
  [ -n "$MSG" ] || MSG="Update $(date '+%Y-%m-%d %H:%M')"
  git commit -q -m "$MSG"
  ok "Committed: $MSG"
fi

# ---- 4. bring in anything that is already on GitHub, then push ---------------------------
say "Checking $REMOTE_URL ..."
if ! git fetch -q "$REMOTE" "$BRANCH" 2>/tmp/git_push_err.$$; then
  cat /tmp/git_push_err.$$ >&2; rm -f /tmp/git_push_err.$$
  die "Could not reach GitHub. Check your internet connection and that you are logged in to GitHub."
fi
rm -f /tmp/git_push_err.$$

if git rev-parse -q --verify "$REMOTE/$BRANCH" >/dev/null; then
  BEHIND="$(git rev-list --count "HEAD..$REMOTE/$BRANCH")"
  AHEAD="$(git rev-list --count "$REMOTE/$BRANCH..HEAD")"
else
  BEHIND=0
  AHEAD="$(git rev-list --count HEAD)"
fi

if [ "$BEHIND" -gt 0 ]; then
  say "GitHub has $BEHIND newer commit(s) - merging them in first"
  git pull --rebase -q "$REMOTE" "$BRANCH" || die "Could not combine your changes with the ones on GitHub automatically.
Fix the conflicts shown by 'git status', then run: git rebase --continue   and run this script again."
  AHEAD="$(git rev-list --count "$REMOTE/$BRANCH..HEAD")"
fi

if [ "$AHEAD" -eq 0 ]; then
  ok "Everything is already on GitHub. Nothing to push."
  exit 0
fi

say "Pushing $AHEAD commit(s) to $REMOTE/$BRANCH ..."
if git push -u "$REMOTE" "$BRANCH"; then
  echo
  ok "Done. Published to ${REMOTE_URL%.git}"
else
  echo
  warn "The push was refused. Most common reasons:"
  warn "  - you are not logged in to GitHub on this computer (https) or your SSH key is not added to your account"
  warn "  - the repository does not exist or you have no write access to it"
  exit 1
fi
