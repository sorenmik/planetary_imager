"""Is a newer version out? Asks GitHub for the project's latest release.

One HTTPS request to GitHub's public API, no account. Nothing about the user or the computer is sent
beyond what every web request carries (GitHub sees the IP address, as with any visit to github.com).
The app asks at most once a day (Setup tab: on/off, "Check now"); offline it simply finds nothing.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass

from . import __version__

REPO = "sorenmik/planetary_imager"
LATEST_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{REPO}/releases"
CHECK_EVERY_S = 24 * 3600.0  # ask GitHub at most this often (the answer is remembered in the settings)


@dataclass(frozen=True)
class Release:
    version: str  # "0.2.0" (the tag without its "v")
    url: str  # the release's page: notes and downloads


def parse_version(text: str) -> tuple[int, int, int, int] | None:
    """"v0.2.0" -> (0, 2, 0, 1). A pre-release ("0.2.0-rc1") sorts before its release: (0, 2, 0, 0).
    None when the text is not a version."""
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)([-+].*)?", (text or "").strip())
    if m is None:
        return None
    final = 0 if (m.group(4) or "").startswith("-") else 1  # "+build" metadata does not make it older
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), final


def is_newer(version: str, than: str = __version__) -> bool:
    """True when `version` is a later version than `than` (False if either is not a version)."""
    a, b = parse_version(version), parse_version(than)
    return a is not None and b is not None and a > b


def latest_release(timeout: float = 5.0, url: str = LATEST_URL) -> Release | None:
    """The newest published release (drafts and pre-releases are not), or None if GitHub has none.
    Raises OSError / ValueError when GitHub cannot be reached or answers nonsense."""
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": "planetary-imager"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:  # no release published yet
            return None
        raise
    if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
        return None
    tag = str(data.get("tag_name") or "")
    if parse_version(tag) is None:
        return None
    return Release(tag.strip().lstrip("v"), str(data.get("html_url") or RELEASES_PAGE))
