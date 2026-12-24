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
# If dist/PhotoDeduplicator.exe exists (from build_exe.bat) and is newer than the code, it
# replaces GitHub's build on the Release, and that Release is marked as the latest one.
# This needs a GitHub login the script can use for uploading: GH_TOKEN, "gh auth login",
# or the one git has saved on this computer.
#   --no-local-exe keep the .exe that GitHub builds
#   --force-exe    upload the local .exe even if code files are newer than it
#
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

DRY_RUN=0; STATUS_ONLY=0; RELEASE=ask; WAIT=1; USE_EXE=1; FORCE_EXE=0
LOCAL_EXE="dist/PhotoDeduplicator.exe"
EXE_NAME="PhotoDeduplicator.exe"
API_URL="${GITHUB_API:-https://api.github.com}"
UPLOAD_URL="${GITHUB_UPLOADS:-https://uploads.github.com}"
MSG=""
for arg in "$@"; do
  case "$arg" in
    -n|--dry-run)  DRY_RUN=1 ;;
    --status)      STATUS_ONLY=1 ;;
    -y|--yes)      RELEASE=yes ;;
    --no-release)  RELEASE=no ;;
    --no-wait)     WAIT=0 ;;
    --no-local-exe) USE_EXE=0 ;;
    --force-exe)   FORCE_EXE=1 ;;
    -h|--help)     sed -n '2,29p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    -*)            die "Unknown option: $arg  (see ./git_push.sh --help)" ;;
    *)             MSG="$arg" ;;
  esac
done

command -v git >/dev/null 2>&1 || die "git is not installed. Get it from https://git-scm.com/downloads"

# ---- version from changelog.py (the newest entry is the current version) ------------------
VERSION="${RELEASE_VERSION:-}"
if [ -z "$VERSION" ] && [ -f changelog.py ]; then
  # only look inside the CHANGELOG list, not at examples in the file's comments
  VERSION="$(sed -n '/^CHANGELOG/,$p' changelog.py | grep -m1 -oE '"version": *"[0-9]+\.[0-9]+\.[0-9]+"' | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' || true)"
fi
TAG="${VERSION:+v$VERSION}"

# ---- helpers for the GitHub Release ---------------------------------------------------------
repo_slug() {   # owner/name from the remote URL (https or ssh)
  git remote get-url "$REMOTE" 2>/dev/null | sed -E 's#^(https?://[^/]+/|git@[^:]+:)##; s#\.git$##'
}
tag_on_github() {   # true if the tag exists on GitHub
  [ -n "$(git ls-remote --tags "$REMOTE" "refs/tags/$1" 2>/dev/null)" ]
}

TOKEN=""
find_token() {   # sets TOKEN; returns 1 if there is no GitHub login to use
  [ -n "$TOKEN" ] && return 0
  TOKEN="${GH_TOKEN:-${GITHUB_TOKEN:-}}"
  if [ -z "$TOKEN" ] && command -v gh >/dev/null 2>&1; then TOKEN="$(gh auth token 2>/dev/null || true)"; fi
  if [ -z "$TOKEN" ]; then    # the login git saved for https://github.com (never asks here)
    TOKEN="$(printf 'protocol=https\nhost=github.com\n\n' | GIT_TERMINAL_PROMPT=0 GCM_INTERACTIVE=never \
             GIT_ASKPASS= SSH_ASKPASS= git credential fill 2>/dev/null | sed -n 's/^password=//p' || true)"
  fi
  [ -n "$TOKEN" ]
}
gh_curl() {      # curl with the login; the token is passed on stdin so it never shows in process lists
  printf 'header = "Authorization: Bearer %s"\n' "$TOKEN" |
    curl -fsSL -K - -H "Accept: application/vnd.github+json" "$@"
}
api() {
  local url="$API_URL/repos/$(repo_slug)/$1"
  if [ -n "$TOKEN" ] && gh_curl "$url" 2>/dev/null; then return 0; fi
  curl -fsSL -H "Accept: application/vnd.github+json" "$url" 2>/dev/null || true
}
json_first() {      # first value of a JSON string field, e.g. json_first status
  grep -oE "\"$1\": *\"[^\"]*\"" | head -1 | sed -E 's/.*: *"([^"]*)"/\1/' || true
}
release_exe_url() {  # download URL of the .exe attached to the release, if any
  api "releases/tags/$1" | grep -oE '"browser_download_url": *"[^"]*\.exe"' | head -1 | sed -E 's/.*: *"([^"]*)"/\1/' || true
}
# ---- the locally built .exe -------------------------------------------------------------------
exe_usable() {   # is there a local .exe that matches the code? Says why not.
  [ "$USE_EXE" = 1 ] && [ -f "$LOCAL_EXE" ] || return 1
  if [ "$(head -c 2 "$LOCAL_EXE")" != "MZ" ]; then
    warn "$LOCAL_EXE is not a Windows program - it will not be uploaded."; return 1
  fi
  local newer=""
  newer="$( (find . -maxdepth 1 \( -name '*.py' -o -name requirements.txt \) -newer "$LOCAL_EXE"
             [ -d models ] && find models -type f -newer "$LOCAL_EXE") 2>/dev/null | sed 's#^\./##' | tr '\n' ' ')"
  if [ -n "$newer" ] && [ "$FORCE_EXE" = 0 ]; then
    warn "$LOCAL_EXE is OLDER than: $newer"
    warn "It will not be uploaded. Run build_exe.bat again (or use --force-exe if you are sure)."
    return 1
  fi
  return 0
}

list_assets() {  # reads GitHub's asset list, prints: id|name|sha256
  tr -d '\n\r' | sed -E 's/, *"/\n"/g; s/\{ *"/\n"/g' | awk '
    /^"url": *"[^"]*\/releases\/assets\/[0-9]+"/ { if (id != "") print id "|" name "|" sum
        id = $0; sub(/.*\/assets\//, "", id); sub(/".*/, "", id); name = ""; sum = "" }
    /^"name": *"/ && id != "" && name == "" { name = $0; sub(/^"name": *"/, "", name); sub(/".*/, "", name) }
    /^"digest": *"sha256:/ { sum = $0; sub(/.*sha256:/, "", sum); sub(/".*/, "", sum) }
    END { if (id != "") print id "|" name "|" sum }'
}

upload_local_exe() {   # put the local .exe on the release of tag $1 and make that release the latest
  local tag="$1" slug base rid assets old="" oldsum="" part="${EXE_NAME%.exe}-upload.exe" reply new size sum aid aname asum
  slug="$(repo_slug)"; base="$API_URL/repos/$slug"
  command -v curl >/dev/null 2>&1 || { warn "curl not found - upload $LOCAL_EXE by hand."; return 1; }
  if ! find_token; then
    warn "No GitHub login to upload with, so the release keeps GitHub's own build."
    warn "Either run 'gh auth login' (https://cli.github.com) and run this script again,"
    warn "or drag $LOCAL_EXE onto https://github.com/$slug/releases/edit/$tag"
    return 1
  fi
  rid="$(api "releases/tags/$tag" | grep -m1 -oE '"id": *[0-9]+' | head -1 | grep -oE '[0-9]+' || true)"
  [ -n "$rid" ] || { warn "There is no Release for $tag yet. Run ./git_push.sh again once it exists."; return 1; }
  size="$(wc -c < "$LOCAL_EXE" | tr -d ' ')"
  sum="$(sha256sum "$LOCAL_EXE" 2>/dev/null | cut -d' ' -f1 || true)"
  assets="$(api "releases/$rid/assets?per_page=100" | list_assets)"
  while IFS='|' read -r aid aname asum; do
    [ "$aname" = "$EXE_NAME" ] && { old="$aid"; oldsum="$asum"; }
    [ "$aname" = "$part" ] && gh_curl -X DELETE "$base/releases/assets/$aid" >/dev/null 2>&1   # left over
  done <<< "$assets"
  if [ -n "$sum" ] && [ "$sum" = "$oldsum" ]; then
    ok "Your local .exe is already the download of $tag."
  else
    say "Uploading $LOCAL_EXE ($((size / 1048576)) MB) to release $tag ..."
    # under a temporary name first: if the upload fails, the old download stays
    if ! reply="$(gh_curl --progress-bar -H "Content-Type: application/octet-stream" --data-binary "@$LOCAL_EXE" \
                  "$UPLOAD_URL/repos/$slug/releases/$rid/assets?name=$part")"; then
      warn "Upload failed (check that your login may write to $slug). The release is unchanged."; return 1
    fi
    new="$(printf '%s' "$reply" | grep -m1 -oE '"id": *[0-9]+' | head -1 | grep -oE '[0-9]+' || true)"
    if [ -z "$new" ] || ! printf '%s' "$reply" | grep -qE "\"size\": *$size[^0-9]"; then
      [ -n "$new" ] && gh_curl -X DELETE "$base/releases/assets/$new" >/dev/null 2>&1
      warn "The upload was incomplete. The release is unchanged."; return 1
    fi
    if [ -n "$old" ] && ! gh_curl -X DELETE "$base/releases/assets/$old" >/dev/null; then
      warn "Could not remove the old $EXE_NAME. Your file is on the release as $part."; return 1
    fi
    gh_curl -X PATCH "$base/releases/assets/$new" -d "{\"name\":\"$EXE_NAME\"}" >/dev/null ||
      { warn "Uploaded, but could not rename it. Rename $part to $EXE_NAME on the release page."; return 1; }
    ok "Your local .exe is now the download of $tag."
  fi
  gh_curl -X PATCH "$base/releases/$rid" -d '{"make_latest":"true"}' >/dev/null ||
    warn "Could not mark $tag as the latest release."
  echo "     Default download: https://github.com/$slug/releases/latest/download/$EXE_NAME"
}

offer_exe_for_released() {   # version already released: put a newly built .exe on it
  [ "$RELEASE" = no ] && return 0
  exe_usable || return 0
  git fetch -q "$REMOTE" "refs/tags/$TAG:refs/tags/$TAG" 2>/dev/null || true
  if ! git diff --quiet "$TAG" HEAD -- '*.py' models requirements.txt 2>/dev/null; then
    warn "The code has changed since $TAG, so the local .exe is not uploaded to it."
    warn "Add a new version to changelog.py to release these changes."
    return 0
  fi
  if [ "$RELEASE" = ask ]; then
    [ -t 0 ] || return 0
    read -r -p "    Use your local $LOCAL_EXE as the download of $TAG? [Y/n] " ans
    case "${ans:-y}" in [Yy]*) ;; *) return 0 ;; esac
  fi
  upload_local_exe "$TAG"
}

release_missing() {  # true only if GitHub clearly answers that there is no Release for tag $1
  local url="$API_URL/repos/$(repo_slug)/releases/tags/$1" code
  if [ -n "$TOKEN" ]; then code="$(gh_curl -o /dev/null -w '%{http_code}' "$url" 2>/dev/null || true)"
  else code="$(curl -sSL -o /dev/null -w '%{http_code}' "$url" 2>/dev/null || true)"; fi
  [ "$code" = 404 ]
}
build_state() {      # "status conclusion" of the newest build of tag $1, e.g. "completed failure"
  local run
  run="$(api "actions/runs?branch=$1&per_page=1")"
  echo "$(printf '%s' "$run" | json_first status) $(printf '%s' "$run" | json_first conclusion)"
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
    # only the build of this commit: an earlier, failed one must not count
    run="$(api "actions/runs?branch=$tag&head_sha=$(git rev-list -n1 "$tag")&per_page=1")"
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
  return 1
}

if [ "$STATUS_ONLY" = 1 ]; then
  [ -n "$TAG" ] || die "No version found in changelog.py."
  say "Current version (changelog.py): $VERSION"
  if tag_on_github "$TAG"; then
    url="$(release_exe_url "$TAG")"
    if [ -n "$url" ]; then ok "$TAG is released: https://github.com/$(repo_slug)/releases/tag/$TAG"
    else warn "$TAG is tagged on GitHub but NOT released (build: $(build_state "$TAG")). Run ./git_push.sh to retry."; fi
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
    if tag_on_github "$TAG" && release_missing "$TAG"; then say "Release: $TAG has no Release yet - a real run would offer to build it again."
    elif tag_on_github "$TAG"; then say "Release: $TAG is already published - no new release."
    else say "Release: $TAG is new - a real run would offer to publish it (GitHub builds the .exe)."; fi
    if exe_usable; then say "Local .exe: $LOCAL_EXE is up to date - it would become the release download."; fi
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

RETRY=0
if tag_on_github "$TAG"; then
  if release_missing "$TAG"; then       # the tag is there, but its build never made a Release
    state="$(build_state "$TAG")"
    case "$state" in
      completed*) RETRY=1 ;;
      *) warn "$TAG is not released yet: GitHub is still building it. See https://github.com/$(repo_slug)/actions"; exit 0 ;;
    esac
  else
    ok "Version $VERSION is already released (https://github.com/$(repo_slug)/releases/tag/$TAG)."
    offer_exe_for_released || exit 1
    exit 0
  fi
fi

echo
if [ "$RETRY" = 1 ]; then
  warn "$TAG was pushed before, but no Release was created (build: ${state#completed })."
  say "The tag can be moved to your latest commit so that GitHub builds it again."
else
  say "Version $VERSION (from changelog.py) has not been released yet."
fi
WITH_EXE=0
if exe_usable; then
  WITH_EXE=1
  say "Your $LOCAL_EXE will be the release download (instead of GitHub's build)."
fi
if [ "$RELEASE" = ask ]; then
  if [ -t 0 ]; then
    read -r -p "    Publish release $TAG now? [Y/n] " ans
    case "${ans:-y}" in [Yy]*) ;; *) ok "Not released. Run ./git_push.sh again when you are ready."; exit 0 ;; esac
  else
    ok "Not released (no terminal to ask). Run ./git_push.sh --yes to publish $TAG."; exit 0
  fi
fi

FORCE=()
if [ "$RETRY" = 1 ]; then
  git tag -d "$TAG" >/dev/null 2>&1 || true
  FORCE=(--force)
fi
if git rev-parse -q --verify "refs/tags/$TAG" >/dev/null; then
  [ "$(git rev-list -n1 "$TAG")" = "$(git rev-parse HEAD)" ] || die "A local tag $TAG exists on an older commit. Delete it with: git tag -d $TAG   and run again."
else
  git tag -a "$TAG" -m "Photo Deduplicator $VERSION"
fi
git push -q ${FORCE[@]+"${FORCE[@]}"} "$REMOTE" "refs/tags/$TAG" || die "Could not push the tag $TAG."
ok "Tag $TAG pushed - the release build has started."

if [ "$WITH_EXE" = 1 ]; then
  find_token || true      # also avoids GitHub's limit on anonymous requests while waiting
  wait_for_release "$TAG" || { warn "Run ./git_push.sh again after the build is fixed."; exit 1; }
  upload_local_exe "$TAG" || exit 1
elif [ "$WAIT" = 1 ]; then
  wait_for_release "$TAG"
fi
exit 0
