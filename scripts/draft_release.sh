#!/usr/bin/env bash
# Put built archives in the DRAFT GitHub release of a version; the draft is created if there is none.
#
#   scripts/draft_release.sh 0.2.0 dist/planetary-imager-0.2.0-linux-x64.tar.gz ...
#
# A draft is visible only to people who can write to the repository. Nothing here ever publishes one, and a
# release that is already public is refused: publish by hand on GitHub after trying the files.
# The text is the "## 0.2.0" section of CHANGELOG.md. Used by .github/workflows/release.yml and by
# make_release.sh --upload-only.
set -euo pipefail
source "$(dirname "$0")/common.sh"

[ $# -ge 2 ] || { sed -n '2,9p' "$0"; exit 1; }
VERSION="${1#v}"; shift
TAG="v$VERSION"
for f in "$@"; do [ -f "$f" ] || die "file not found: $f"; done

NOTES="$(mktemp)"
trap 'rm -f "$NOTES"' EXIT
awk -v v="## $VERSION" '{ sub(/\r$/, "") }
    index($0, v) == 1 && (length($0) == length(v) || substr($0, length(v) + 1, 1) == " ") { f = 1; next }
    f && /^## / { exit } f' "$REPO_ROOT/CHANGELOG.md" > "$NOTES"
grep -q '[^[:space:]]' "$NOTES" || die "CHANGELOG.md has no text for $VERSION"

# the list shows drafts too, and a failed request stops the script here rather than looking like "no release"
DRAFT="$(gh release list --limit 1000 --json tagName,isDraft \
         --jq ".[] | select(.tagName == \"$TAG\") | .isDraft")"
TITLE="Planetary Imager $VERSION"
case "$VERSION" in
    *-*) ;;                         # "0.2.0-beta.1" says it already
    0.*) TITLE="$TITLE (beta)" ;;   # everything before 1.0.0
esac
case "$DRAFT" in
    "")   gh release create "$TAG" "$@" --draft --verify-tag --title "$TITLE" --notes-file "$NOTES" ;;
    true) gh release upload "$TAG" "$@" --clobber ;;
    *)    die "$TAG is already public (or there are several): not changing it" ;;
esac
info "Draft release $TAG is ready. Try the files, then press 'Publish release' on GitHub."
