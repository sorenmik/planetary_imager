"""Is a newer version out? Asks GitHub for the project's releases.

One HTTPS request to GitHub's public API, no account. Nothing about the user or the computer is sent
beyond what every web request carries (GitHub sees the IP address, as with any visit to github.com).
The app asks at most once a day (Setup tab: on/off, "Check now"); offline it simply finds nothing.
"""
from __future__ import annotations

import json
import re
import urllib.request
from dataclasses import dataclass

from . import __version__

REPO = "sorenmik/planetary_imager"
RELEASES_URL = f"https://api.github.com/repos/{REPO}/releases?per_page=20"  # (newest first, no drafts)
RELEASES_PAGE = f"https://github.com/{REPO}/releases"
USER_AGENT = "planetary-imager"  # what the program calls itself: GitHub wants a name with every request
CHECK_EVERY_S = 24 * 3600.0  # ask GitHub at most this often (the answer is remembered in the settings)


@dataclass(frozen=True)
class Release:
    version: str  # "0.2.0" (the tag without its "v")
    url: str  # the release's page: notes and downloads


def parse_version(text: str) -> tuple | None:
    """A version as something to compare: "v0.2.0" -> (0, 2, 0, (1,)). A pre-release sorts before its release and
    after the ones before it: 0.2.0-beta.1 < 0.2.0-beta.2 < 0.2.0-rc1 < 0.2.0. None: not a version."""
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+.*)?", (text or "").strip())
    if m is None:
        return None
    pre: tuple = (1,)
    if m.group(4):  # numbers as numbers (beta.10 after beta.9), and before words
        pre = (0, *((0, int(p), "") if p.isdigit() else (1, 0, p.lower())
                    for p in re.findall(r"\d+|[A-Za-z]+", m.group(4))))
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), pre


def is_beta(version: str = __version__) -> bool:
    """Everything before 1.0.0 is a beta, and so is a pre-release (1.2.0-beta.1)."""
    v = parse_version(version)
    return v is not None and (v[0] == 0 or v[3] != (1,))


def version_text(version: str = __version__) -> str:
    """The version as people read it: "0.1.0 beta" ("0.2.0-rc1" already says what it is)."""
    return f"{version} beta" if is_beta(version) and "-" not in version else version


def is_newer(version: str, than: str = __version__) -> bool:
    """True when `version` is a later version than `than` (False if either is not a version)."""
    a, b = parse_version(version), parse_version(than)
    return a is not None and b is not None and a > b


def latest_release(timeout: float = 5.0, url: str = RELEASES_URL, running: str = __version__,
                   user_agent: str = USER_AGENT) -> Release | None:
    """The newest published release, or None if GitHub has none. One that GitHub marks as a pre-release counts only
    while `running` is a beta itself: testers get the next beta, everybody else waits for the finished version.
    Another program that uses this one as a library gives its own url, version and user_agent: its name, and nothing
    about the user or the computer.
    Raises OSError / ValueError when GitHub cannot be reached or answers nonsense."""
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": user_agent})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8"))
    if not isinstance(data, list):
        raise ValueError("not a list of releases")
    best = None
    for d in data:
        tag = str(d.get("tag_name") or "").strip()
        v = parse_version(tag)
        if v is None or d.get("draft"):
            continue
        if (d.get("prerelease") or v[3] != (1,)) and not is_beta(running):
            continue
        if best is None or v > best[0]:
            best = v, Release(tag.lstrip("v"), str(d.get("html_url") or RELEASES_PAGE))
    return best[1] if best else None
