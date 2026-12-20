#!/usr/bin/env bash
# git_push.sh - commit your changes, push them to GitHub and publish new versions.
#
#   ./git_push.sh                      commit with an automatic message, then push
#   ./git_push.sh "Fix scrolling bug"  commit with your own message, then push
#   ./git_push.sh --dry-run            show what would be committed, change nothing
#   ./git_push.sh --status             show whether the current version is released
#
# Releases: the version is read from changelog.py (the newest entry). If that version has
# not been published yet, the script offers to publish it: it pushes the tag vX.Y.Z and
# GitHub then builds PhotoDeduplicator.exe and attaches it to a new Release (about 2 min).
#   --yes          publish a new version without asking
#   --no-release   only push the code, never publish a release
#   --no-wait      do not wait for GitHub to finish building the release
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

DRY_RUN=0; STATUS_ONLY=0; RELEASE=ask; WAIT=1
MSG=""
for arg in "$@"; do
  case "$arg" in
    -n|--dry-run)  DRY_RUN=1 ;;
    --status)      STATUS_ONLY=1 ;;
    -y|--yes)      RELEASE=yes ;;
    --no-release)  RELEASE=no ;;
    --no-wait)     WAIT=0 ;;
    -h|--help)     sed -n '2,21p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    -*)            die "Unknown option: $arg  (see ./git_push.sh --help)" ;;
    *)             MSG="$arg" ;;
  esac
done

command -v git >/dev/null 2>&1 || die "git is not installed. Get it from https://git-scm.com/downloads"

# ---- version from changelog.py (the newest entry is the current version) ------------------
VERSION="${RELEASE_VERSION:-}"
if [ -z "$VERSION" ] && [ -f changelog.py ]; then
  VERSION="$(grep -m1 -oE '"version": *"[0-9]+\.[0-9]+\.[0-9]+"' changelog.py | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' || true)"
fi
TAG="${VERSION:+v$VERSION}"

# ---- helpers for the GitHub Release ---------------------------------------------------------
repo_slug() {   # owner/name from the remote URL (https or ssh)
  git remote get-url "$REMOTE" 2>/dev/null | sed -E 's#^(https?://[^/]+/|git@[^:]+:)##; s#\.git$##'
}
tag_on_github() {   # true if the tag exists on GitHub
  [ -n "$(git ls-remote --tags "$REMOTE" "refs/tags/$1" 2>/dev/null)" ]
}
api() { curl -fsSL -H "Accept: application/vnd.github+json" "https://api.github.com/repos/$(repo_slug)/$1" 2>/dev/null || true; }
json_first() {      # first value of a JSON string field, e.g. json_first status
  grep -oE "\"$1\": *\"[^\"]*\"" | head -1 | sed -E 's/.*: *"([^"]*)"/\1/'
}
release_exe_url() {  # download URL of the .exe attached to the release, if any
  api "releases/tags/$1" | grep -oE '"browser_download_url": *"[^"]*\.exe"' | head -1 | sed -E 's/.*: *"([^"]*)"/\1/'
}
wait_for_release() {
  local tag="$1" slug status concl url i
  slug="$(repo_slug)"
  command -v curl >/dev/null 2>&1 || { warn "curl not found - check https://github.com/$slug/actions yourself."; return 0; }
  say "GitHub is building PhotoDeduplicator.exe for $tag (usually about 2 minutes) ..."
  for i in $(seq 1 60); do        # up to ~15 minutes
    url="$(release_exe_url "$tag")"
    if [ -n "$url" ]; then
      echo; ok "Release $tag is published with the .exe:"
      echo "     https://github.com/$slug/releases/tag/$tag"
      echo "     $url"
      return 0
    fi
    run="$(api "actions/runs?branch=$tag&per_page=1")"
    status="$(printf '%s' "$run" | json_first status)"
    concl="$(printf '%s' "$run" | json_first conclusion)"
    if [ "$status" = "completed" ] && [ "$concl" != "success" ]; then
      echo; warn "The build for $tag failed ($concl). See: https://github.com/$slug/actions"
      return 1
    fi
    printf '\r    build: %-12s (%ds)' "${status:-waiting}" $((i * 15))
    sleep 15
  done
  echo; warn "Still not finished. Check: https://github.com/$slug/actions"
}

if [ "$STATUS_ONLY" = 1 ]; then
  [ -n "$TAG" ] || die "No version found in changelog.py."
  say "Current version (changelog.py): $VERSION"
  if tag_on_github "$TAG"; then
    url="$(release_exe_url "$TAG")"
    if [ -n "$url" ]; then ok "$TAG is released: https://github.com/$(repo_slug)/releases/tag/$TAG"
    else warn "$TAG is tagged on GitHub, but its release .exe is not there (yet). See https://github.com/$(repo_slug)/actions"; fi
  else
    warn "$TAG is not released yet. Run ./git_push.sh to publish it."
  fi
  exit 0
fi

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
[ -n "$VERSION" ] && say "Version (from changelog.py): $VERSION"
say "Changes to be committed:"
if git diff --cached --quiet; then
  echo "    (none)"
else
  git diff --cached --stat | sed 's/^/    /'
fi
echo

if [ "$DRY_RUN" = 1 ]; then
  git reset -q
  if [ -n "$TAG" ] && [ "$RELEASE" != no ]; then
    if tag_on_github "$TAG"; then say "Release: $TAG is already published - no new release."
    else say "Release: $TAG is new - a real run would offer to publish it (GitHub builds the .exe)."; fi
  fi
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
  ok "The code is already up to date on GitHub."
else
  say "Pushing $AHEAD commit(s) to $REMOTE/$BRANCH ..."
  if git push -u "$REMOTE" "$BRANCH"; then
    ok "Code published to ${REMOTE_URL%.git}"
  else
    echo
    warn "The push was refused. Most common reasons:"
    warn "  - you are not logged in to GitHub on this computer (https) or your SSH key is not added to your account"
    warn "  - the repository does not exist or you have no write access to it"
    exit 1
  fi
fi

# ---- 5. publish a release for a new version ------------------------------------------------
[ -n "$TAG" ] || { warn "No version found in changelog.py - no release published."; exit 0; }
[ "$RELEASE" = no ] && exit 0

if tag_on_github "$TAG"; then
  ok "Version $VERSION is already released (https://github.com/$(repo_slug)/releases/tag/$TAG)."
  exit 0
fi

echo
say "Version $VERSION (from changelog.py) has not been released yet."
if [ "$RELEASE" = ask ]; then
  if [ -t 0 ]; then
    read -r -p "    Publish release $TAG now? GitHub will build PhotoDeduplicator.exe and attach it. [Y/n] " ans
    case "${ans:-y}" in [Yy]*) ;; *) ok "Not released. Run ./git_push.sh again when you are ready."; exit 0 ;; esac
  else
    ok "Not released (no terminal to ask). Run ./git_push.sh --yes to publish $TAG."; exit 0
  fi
fi

if git rev-parse -q --verify "refs/tags/$TAG" >/dev/null; then
  [ "$(git rev-list -n1 "$TAG")" = "$(git rev-parse HEAD)" ] || die "A local tag $TAG exists on an older commit. Delete it with: git tag -d $TAG   and run again."
else
  git tag -a "$TAG" -m "Photo Deduplicator $VERSION"
fi
git push -q "$REMOTE" "$TAG" || die "Could not push the tag $TAG."
ok "Tag $TAG pushed - the release build has started."

[ "$WAIT" = 1 ] && wait_for_release "$TAG"
exit 0
