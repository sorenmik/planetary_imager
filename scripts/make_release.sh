#!/usr/bin/env bash
# Set a version, build the executable for this OS and publish it as a GitHub release.
#
#   scripts/make_release.sh 0.2.0                 bump to 0.2.0, test, build, tag v0.2.0, push, create release
#   scripts/make_release.sh 0.2.0 --draft         create the release as a draft
#   scripts/make_release.sh 0.2.0 --notes FILE    release notes from FILE (default: the "## 0.2.0" section
#                                           of CHANGELOG.md)
#   scripts/make_release.sh 0.2.0 --upload-only   only build and attach this OS's archive to the existing
#                                           v0.2.0 release (run on the second OS, e.g. Linux after Windows)
#   --skip-tests   do not run pytest first      --yes   do not ask before pushing
#
# Before a release: write what is new under "## 0.2.0 — unreleased" in CHANGELOG.md and add a row
# "| 0.2.0 | unreleased | ... |" to the Releases table in README.md; the script puts in the date.
#
# Needs: a clean git working tree, a remote called "origin" on GitHub, and the GitHub CLI (gh)
# logged in (gh auth login).
set -euo pipefail
source "$(dirname "$0")/common.sh"

VERSION=""
DRAFT=0
NOTES=""
UPLOAD_ONLY=0
SKIP_TESTS=0
YES=0
while [ $# -gt 0 ]; do
    case "$1" in
        --draft) DRAFT=1 ;;
        --notes) shift; NOTES="${1:-}"; [ -f "$NOTES" ] || die "notes file not found: $NOTES"
                 NOTES="$(cd "$(dirname "$NOTES")" && pwd)/$(basename "$NOTES")" ;;
        --upload-only) UPLOAD_ONLY=1 ;;
        --skip-tests) SKIP_TESTS=1 ;;
        --yes|-y) YES=1 ;;
        -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
        -*) die "unknown option: $1" ;;
        *) [ -z "$VERSION" ] || die "version given twice"; VERSION="${1#v}" ;;
    esac
    shift
done

if [ -z "$VERSION" ]; then
    read -r -p "Version to release (current $(app_version)): " VERSION
    VERSION="${VERSION#v}"
fi
[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+([-.+][0-9A-Za-z.]+)?$ ]] || die "not a semantic version: $VERSION"
TAG="v$VERSION"
cd "$REPO_ROOT"

# --- preconditions -------------------------------------------------------------------
command -v git >/dev/null || die "git not found"
command -v gh >/dev/null || die "GitHub CLI 'gh' not found - install it from https://cli.github.com and run 'gh auth login'"
gh auth status >/dev/null 2>&1 || die "gh is not logged in - run 'gh auth login'"
git rev-parse --is-inside-work-tree >/dev/null 2>&1 || die "not a git repository"
git remote get-url origin >/dev/null 2>&1 || die "no git remote 'origin' - add one: git remote add origin git@github.com:<you>/<repo>.git"
git rev-parse HEAD >/dev/null 2>&1 || die "the repository has no commits yet"

confirm() {
    [ $YES = 1 ] && return 0
    read -r -p "$1 [y/N] " a
    [[ "$a" =~ ^[Yy]$ ]] || die "aborted"
}

# --- upload-only: attach this platform's build to an existing release ---------------
if [ $UPLOAD_ONLY = 1 ]; then
    gh release view "$TAG" >/dev/null 2>&1 || die "release $TAG does not exist yet"
    git fetch --tags origin >/dev/null 2>&1 || true
    [ "$(git rev-parse HEAD)" = "$(git rev-parse "$TAG^{commit}" 2>/dev/null)" ] ||
        die "HEAD is not at $TAG - run: git checkout $TAG"
    [ "$(app_version)" = "$VERSION" ] || die "source version $(app_version) != $VERSION"
    ARCHIVE="$("$REPO_ROOT/scripts/make_executable.sh" | tail -n 1)"
    confirm "Upload $ARCHIVE to release $TAG?"
    gh release upload "$TAG" "$ARCHIVE" --clobber
    info "Uploaded $(basename "$ARCHIVE") to $TAG"
    exit 0
fi

[ -z "$(git status --porcelain)" ] || die "working tree is not clean - commit or stash first"
git rev-parse -q --verify "refs/tags/$TAG" >/dev/null && die "tag $TAG already exists locally"
git ls-remote --exit-code --tags origin "refs/tags/$TAG" >/dev/null 2>&1 && die "tag $TAG already exists on origin"
BRANCH="$(git rev-parse --abbrev-ref HEAD)"
[ "$BRANCH" != HEAD ] || die "detached HEAD - check out a branch first"

# --- what is new: CHANGELOG.md section and README.md table row -------------------------
VERSION_RE="${VERSION//./\\.}"
grep -qE "^## ${VERSION_RE}( |$)" CHANGELOG.md ||
    die "CHANGELOG.md has no section '## $VERSION — unreleased': write what is new first"
grep -qE "^\| *v?${VERSION_RE} *\|" README.md ||
    die "README.md's Releases table has no row '| $VERSION | unreleased | ... |'"

# --- bump version (rolled back if anything fails before the commit) ------------------
OLD_VERSION="$(app_version)"
INIT=src/planetary_imager/__init__.py
COMMITTED=0
rollback() {
    if [ $COMMITTED = 0 ] && [ -n "$(git status --porcelain -- "$INIT" CHANGELOG.md README.md)" ]; then
        warn "rolling back the version and date changes"
        git checkout -- "$INIT" CHANGELOG.md README.md
    fi
}
trap rollback EXIT

if [ "$OLD_VERSION" != "$VERSION" ]; then
    info "Version $OLD_VERSION -> $VERSION"
    sed -i.bak "s/^__version__ = \".*\"/__version__ = \"$VERSION\"/" "$INIT" && rm -f "$INIT.bak"
    [ "$(app_version)" = "$VERSION" ] || die "failed to write version"
else
    info "Version is already $VERSION"
fi

# --- test + build ----------------------------------------------------------------------
ensure_venv "gui,dev,build"
PY="$(venv_python)"
if [ $SKIP_TESTS = 0 ]; then
    info "Running tests"
    "$PY" -m pytest -q || die "tests failed - not releasing"
fi
ARCHIVE="$("$REPO_ROOT/scripts/make_executable.sh" | tail -n 1)"
[ -f "$ARCHIVE" ] || die "build did not produce an archive"

# --- commit, tag, push, release ----------------------------------------------------------
echo
info "Ready to publish:"
echo "    version : $VERSION  (tag $TAG on branch $BRANCH)"
echo "    remote  : $(git remote get-url origin)"
echo "    asset   : $ARCHIVE"
confirm "Commit the version bump, push $BRANCH + $TAG to origin and create the GitHub release?"

TODAY="$(date +%Y-%m-%d)"
sed -i.bak -E "s/^(## ${VERSION_RE}) — unreleased/\1 — $TODAY/" CHANGELOG.md && rm -f CHANGELOG.md.bak
sed -i.bak -E "s/^(\| *v?${VERSION_RE} *\|) *unreleased *\|/\1 $TODAY |/" README.md && rm -f README.md.bak
if [ -z "$NOTES" ]; then  # the release text: this version's section of the changelog
    mkdir -p dist
    NOTES="dist/release-notes-$VERSION.md"
    awk -v v="## $VERSION" 'index($0, v) == 1 && (length($0) == length(v) || substr($0, length(v) + 1, 1) == " ") \
        { f = 1; next } f && /^## / { exit } f' CHANGELOG.md > "$NOTES"
    [ -s "$NOTES" ] || die "the CHANGELOG.md section for $VERSION is empty"
fi
git add "$INIT" CHANGELOG.md README.md
git diff --cached --quiet || git commit -q -m "Release $TAG"
COMMITTED=1
git tag -a "$TAG" -m "Planetary Imager $VERSION"
git push origin "$BRANCH"
git push origin "$TAG"

REL_ARGS=("$TAG" "$ARCHIVE" --title "Planetary Imager $VERSION")
[ $DRAFT = 1 ] && REL_ARGS+=(--draft)
REL_ARGS+=(--notes-file "$NOTES")
gh release create "${REL_ARGS[@]}"

info "Released $TAG: $(gh release view "$TAG" --json url -q .url)"
OTHER=linux; [ "$(detect_os)" = linux ] && OTHER=windows
echo "To add the $OTHER build: on a $OTHER machine run  git checkout $TAG && scripts/make_release.sh $VERSION --upload-only"
