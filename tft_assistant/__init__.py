"""Local TFT observation and recommendation application."""
from __future__ import annotations

import json
import re
import urllib.request

APP_VERSION = "1.1.0"
GITHUB_REPO = "Nekodake/TFT_Decision_Engine"
RELEASES_URL = f"https://github.com/{GITHUB_REPO}/releases/latest"
ISSUES_URL = f"https://github.com/{GITHUB_REPO}/issues"
LATEST_RELEASE_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"


def parse_version_tuple(tag: str) -> tuple[int, ...]:
    """Parse a release tag like 'v1.1.0' or '1.2.3-beta' into a comparable integer tuple."""
    nums = re.findall(r"\d+", str(tag or ""))
    return tuple(int(n) for n in nums[:4]) if nums else ()


def is_newer_version(latest: str, current: str = APP_VERSION) -> bool:
    """Return True only when latest parses to a strictly higher numeric version than current."""
    lv = parse_version_tuple(latest)
    cv = parse_version_tuple(current)
    if not lv or not cv:
        return False
    width = max(len(lv), len(cv))
    lv_pad = lv + (0,) * (width - len(lv))
    cv_pad = cv + (0,) * (width - len(cv))
    return lv_pad > cv_pad


def check_latest_release(timeout: float = 3.5, *, api_url: str = LATEST_RELEASE_API) -> dict | None:
    """Read-only check against GitHub Releases API; returns dict if newer version exists, else None."""
    try:
        req = urllib.request.Request(
            api_url,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": f"TDE/{APP_VERSION}",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="ignore"))
        tag = str(payload.get("tag_name") or "").strip()
        if not tag or not is_newer_version(tag, APP_VERSION):
            return None
        return {
            "tag": tag,
            "name": str(payload.get("name") or tag).strip(),
            "url": str(payload.get("html_url") or RELEASES_URL).strip(),
        }
    except Exception:
        return None
